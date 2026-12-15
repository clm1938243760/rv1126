from __future__ import annotations

import re
from dataclasses import dataclass
from math import hypot
from typing import Any, Optional

from .native_patient_domain import ValidationError, canonical_patient

_STRONG_SEPARATORS = ":：=-"
_WEAK_SEPARATORS = ";.,、·|"
_ALL_LABEL_SEPARATORS = _STRONG_SEPARATORS + _WEAK_SEPARATORS
_LEADING_NOISE = " \t\r\n·•|"
_LABEL_MIN_SCORE_CAP = 0.30


@dataclass(frozen=True)
class FieldEvidence:
    field_key: str
    value: str
    span_ids: list[int]
    score: float
    relation: str
    label: str
    alternatives: list[dict[str, Any]]


class RuleFieldResolver:
    def resolve(self, ocr_payload: dict[str, Any], field_schema: list[dict[str, Any]]) -> dict[str, Any]:
        spans = _spans_from_payload(ocr_payload)
        all_labels = _collect_schema_labels(field_schema)
        evidence: dict[str, Any] = {}
        missing: list[str] = []
        conflicts: list[str] = []
        patient: dict[str, Any] = {}
        extra_fields: dict[str, Any] = {}

        for definition in field_schema:
            if not bool(definition.get("enabled", True)):
                continue
            item = self._resolve_field(spans, definition, all_labels=all_labels)
            key = str(definition.get("field_key", "")).strip()
            if not key:
                raise ValidationError("OCR field is missing field_key")
            if item is None:
                if bool(definition.get("required", False)):
                    missing.append(key)
                continue
            evidence[key] = {
                "value": item.value,
                "span_ids": item.span_ids,
                "score": item.score,
                "relation": item.relation,
                "label": item.label,
                "alternatives": item.alternatives,
            }
            if item.alternatives:
                conflicts.append(key)
            target = str(definition.get("target", key))
            if target in canonical_patient({}).keys() and target != "extra_fields":
                patient[target] = item.value
            else:
                extra_fields[target] = item.value
        patient["extra_fields"] = extra_fields
        status = "accepted" if evidence and not missing and not conflicts else "review_required"
        return {
            "status": status,
            "patient": canonical_patient(patient),
            "evidence": evidence,
            "missing_fields": missing,
            "conflict_fields": conflicts,
        }

    def _resolve_field(
        self,
        spans: list[dict[str, Any]],
        definition: dict[str, Any],
        all_labels: Optional[list[str]] = None,
    ) -> Optional[FieldEvidence]:
        if str(definition.get("match_mode", "")) == "fixed_roi":
            return self._resolve_fixed_roi(spans, definition, all_labels=all_labels)
        labels = [str(value).strip() for value in definition.get("label_aliases", []) if str(value).strip()]
        schema_labels = list(all_labels) if all_labels is not None else list(labels)
        relation = str(definition.get("relation", "same_text"))
        allowed_relations = definition.get("relations", [relation, "same_line_right", "next_line_same_column", "nearest"])
        allowed = {str(value) for value in allowed_relations}
        # Tuple: (rank_distance, primary_span, value, relation, span_ids, score, matched_label, value_span_ids)
        candidates: list[tuple[float, dict[str, Any], str, str, list[int], float, str, tuple[int, ...]]] = []
        minimum_score = float(definition.get("min_ocr_score", 0.0))
        label_min_score = min(minimum_score, _LABEL_MIN_SCORE_CAP)
        maximum_distance = float(definition.get("max_distance", 0.25))
        char_type = str(definition.get("char_type", "any"))

        anchors = _find_label_anchors(spans, labels, label_min_score)
        for anchor_span, anchor_ids, matched_label, inline_suffix, value_span_for_inline in anchors:
            if inline_suffix and "same_text" in allowed:
                if float(value_span_for_inline.get("score", 0.0)) >= minimum_score:
                    value = _validate_value(inline_suffix, definition)
                    if value:
                        v_id = int(value_span_for_inline["id"])
                        candidates.append((
                            0.0,
                            value_span_for_inline,
                            value,
                            "same_text",
                            list(anchor_ids),
                            float(value_span_for_inline.get("score", 0.0)),
                            matched_label,
                            (v_id,),
                        ))
            # Only search neighbor spans when the anchor does not already hold an unrelated inline value
            # or even if inline failed validation (e.g. stray trailing punctuation).
            anchor_id_set = set(anchor_ids)
            right_neighbors: list[tuple[float, dict[str, Any]]] = []
            other_neighbors: list[tuple[str, float, dict[str, Any]]] = []
            for other in spans:
                if int(other["id"]) in anchor_id_set:
                    continue
                current_relation, distance = _relation(anchor_span, other)
                if current_relation not in allowed or distance > maximum_distance:
                    continue
                if current_relation == "same_line_right":
                    right_neighbors.append((distance, other))
                else:
                    other_neighbors.append((current_relation, distance, other))

            if right_neighbors:
                right_neighbors.sort(key=lambda pair: (_box(pair[1])[0], int(pair[1]["id"])))
                stop_index = len(right_neighbors)
                for idx, (_, neighbor) in enumerate(right_neighbors):
                    neighbor_text = str(neighbor.get("text", "")).strip()
                    if _is_barrier_label(neighbor_text, schema_labels):
                        stop_index = idx
                        break
                bounded_right = right_neighbors[:stop_index]
                consumed_right_ids: set[int] = set()
                for idx, (distance, other) in enumerate(bounded_right):
                    if int(other["id"]) in consumed_right_ids:
                        continue
                    if float(other.get("score", 0.0)) < minimum_score:
                        continue
                    cleaned_first = _clean_adjacent_value(str(other.get("text", "")))
                    if not cleaned_first:
                        continue
                    first_valid = _validate_value(cleaned_first, definition)
                    merged_spans, merged_value = _try_extend_same_row_value(
                        other,
                        [pair[1] for pair in bounded_right[idx + 1:]],
                        cleaned_first,
                        first_valid,
                        definition,
                        schema_labels,
                        minimum_score,
                        char_type,
                    )
                    if merged_value:
                        used_ids = tuple(int(s["id"]) for s in merged_spans)
                        consumed_right_ids.update(used_ids)
                        used_score = min(float(s.get("score", 0.0)) for s in merged_spans)
                        candidates.append((
                            1.0 + distance,
                            other,
                            merged_value,
                            "same_line_right",
                            list(anchor_ids) + list(used_ids),
                            used_score,
                            matched_label,
                            used_ids,
                        ))
                    elif first_valid:
                        v_id = int(other["id"])
                        candidates.append((
                            1.0 + distance,
                            other,
                            first_valid,
                            "same_line_right",
                            list(anchor_ids) + [v_id],
                            float(other.get("score", 0.0)),
                            matched_label,
                            (v_id,),
                        ))

            for current_relation, distance, other in other_neighbors:
                if float(other.get("score", 0.0)) < minimum_score:
                    continue
                neighbor_text = str(other.get("text", "")).strip()
                if _is_barrier_label(neighbor_text, schema_labels):
                    continue
                cleaned = _clean_adjacent_value(neighbor_text)
                value = _validate_value(cleaned, definition)
                if value:
                    relation_rank = {"same_line_right": 1.0, "next_line_same_column": 2.0, "nearest": 3.0}.get(current_relation, 4.0)
                    v_id = int(other["id"])
                    candidates.append((
                        relation_rank + distance,
                        other,
                        value,
                        current_relation,
                        list(anchor_ids) + [v_id],
                        float(other.get("score", 0.0)),
                        matched_label,
                        (v_id,),
                    ))

        if not labels:
            for span in spans:
                if float(span.get("score", 0.0)) < minimum_score:
                    continue
                value = _validate_value(str(span.get("text", "")).strip(), definition)
                if value and _inside_roi(span, definition.get("roi")):
                    v_id = int(span["id"])
                    candidates.append((
                        3.0,
                        span,
                        value,
                        "roi" if definition.get("roi") else "nearest",
                        [v_id],
                        float(span.get("score", 0.0)),
                        "",
                        (v_id,),
                    ))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], -item[5], int(item[1]["id"])))
        best = candidates[0]
        best_value_ids = set(best[7])
        alternatives = [
            {"value": item[2], "span_ids": item[4], "score": item[5], "relation": item[3]}
            for item in candidates[1:]
            if item[2] != best[2]
            and not set(item[7]).issubset(best_value_ids)
            and not best_value_ids.issubset(set(item[7]))
            and abs(item[0] - best[0]) < 0.25
            and abs(item[5] - best[5]) < 0.03
        ]
        return FieldEvidence(
            field_key=str(definition["field_key"]), value=best[2], span_ids=best[4], score=best[5],
            relation=best[3], label=best[6],
            alternatives=alternatives,
        )

    def _resolve_fixed_roi(
        self,
        spans: list[dict[str, Any]],
        definition: dict[str, Any],
        all_labels: Optional[list[str]] = None,
    ) -> Optional[FieldEvidence]:
        field_key = str(definition.get("field_key", "")).strip()
        roi = definition.get("roi")
        if not field_key or not roi:
            return None
        minimum_score = float(definition.get("min_ocr_score", 0.0))
        label_min_score = min(minimum_score, _LABEL_MIN_SCORE_CAP)
        source_name = "roi:%s" % field_key
        roi_spans = [
            span for span in spans
            if str(span.get("recognition_source", "")) == source_name
            or _inside_roi(span, roi)
        ]
        if not roi_spans:
            return None
        roi_spans.sort(
            key=lambda span: (
                0 if str(span.get("recognition_source", "")) == source_name else 1,
                int(span.get("line_id", 0)),
                _box(span)[0],
                int(span.get("id", 0)),
            )
        )
        labels = [
            str(value).strip()
            for value in definition.get("label_aliases", [])
            if str(value).strip()
        ]
        schema_labels = list(all_labels) if all_labels is not None else list(labels)
        char_type = str(definition.get("char_type", "any"))
        join_mode = str(definition.get("join_mode", "single"))

        value_eligible = [span for span in roi_spans if float(span.get("score", 0.0)) >= minimum_score]
        if not value_eligible:
            return None

        label_only_ids: set[int] = set()
        for span in roi_spans:
            text = str(span.get("text", "")).strip()
            if not _clean_adjacent_value(text):
                label_only_ids.add(int(span["id"]))
                continue
            if labels:
                matched, suffix = _match_label_with_suffix(text, labels, allow_digit_boundary=False)
                if matched and not suffix:
                    label_only_ids.add(int(span["id"]))
                    continue
            if _is_generic_label_stub(text):
                label_only_ids.add(int(span["id"]))

        # Only exclude generic label stubs if there is at least one other non-label value-eligible span.
        non_label_value_spans = [span for span in value_eligible if int(span["id"]) not in label_only_ids]
        if not non_label_value_spans:
            label_only_ids = {
                int(span["id"]) for span in roi_spans
                if not _clean_adjacent_value(str(span.get("text", "")).strip())
                or (labels and _match_label_with_suffix(str(span.get("text", "")).strip(), labels, allow_digit_boundary=False)[0]
                    and not _match_label_with_suffix(str(span.get("text", "")).strip(), labels, allow_digit_boundary=False)[1])
            }
            non_label_value_spans = [span for span in value_eligible if int(span["id"]) not in label_only_ids]

        if join_mode == "reading_order":
            pieces: list[str] = []
            used_spans: list[dict[str, Any]] = []
            saw_label_before = False
            for span in roi_spans:
                span_id = int(span["id"])
                if span_id in label_only_ids:
                    saw_label_before = True
                    continue
                if float(span.get("score", 0.0)) < minimum_score:
                    continue
                stripped = _strip_roi_label(str(span.get("text", "")), labels)
                if saw_label_before:
                    stripped = _clean_adjacent_value(stripped)
                if stripped:
                    pieces.append(stripped)
                    used_spans.append(span)
                    saw_label_before = False
            separator = str(definition.get("join_separator", ""))[:8]
            value = _validate_value(separator.join(pieces), definition)
            if not value or not used_spans:
                return None
            return FieldEvidence(
                field_key=field_key,
                value=value,
                span_ids=[int(span["id"]) for span in used_spans],
                score=min(float(span.get("score", 0.0)) for span in used_spans),
                relation="fixed_roi_join",
                label="",
                alternatives=[],
            )

        # Single mode inside fixed_roi:
        # Tuple: (source_rank, tier, distance_rank, neg_score, first_id, value, span_ids, score, label, value_span_ids)
        roi_candidates: list[tuple[int, int, float, float, int, str, list[int], float, str, tuple[int, ...]]] = []

        # 1) Label-anchored matches inside the ROI (configured aliases first, then generic "xxx：" stubs).
        anchors = _find_label_anchors(roi_spans, labels, label_min_score) if labels else []
        if not anchors:
            for span in roi_spans:
                if float(span.get("score", 0.0)) < label_min_score:
                    continue
                text = str(span.get("text", "")).strip()
                if int(span["id"]) in label_only_ids and _is_generic_label_stub(text):
                    anchors.append((span, [int(span["id"])], text.rstrip(" :："), "", span))

        for anchor_span, anchor_ids, matched_label, inline_suffix, value_span_for_inline in anchors:
            source_rank = 0 if str(value_span_for_inline.get("recognition_source", "")) == source_name else 1
            if inline_suffix and float(value_span_for_inline.get("score", 0.0)) >= minimum_score:
                val = _validate_value(inline_suffix, definition)
                if val:
                    score = float(value_span_for_inline.get("score", 0.0))
                    v_id = int(value_span_for_inline["id"])
                    roi_candidates.append((
                        source_rank, 0, 0.0, -score, v_id, val, list(anchor_ids), score, matched_label, (v_id,),
                    ))
            anchor_id_set = set(anchor_ids)
            right_items: list[tuple[float, dict[str, Any]]] = []
            below_items: list[tuple[float, dict[str, Any]]] = []
            for other in non_label_value_spans:
                if int(other["id"]) in anchor_id_set:
                    continue
                rel, dist = _relation(anchor_span, other)
                if rel == "same_line_right":
                    right_items.append((dist, other))
                elif rel == "next_line_same_column":
                    below_items.append((dist, other))
            right_items.sort(key=lambda pair: (_box(pair[1])[0], int(pair[1]["id"])))
            consumed_roi_right_ids: set[int] = set()
            for idx, (dist, other) in enumerate(right_items):
                if int(other["id"]) in consumed_roi_right_ids:
                    continue
                cleaned_first = _clean_adjacent_value(_strip_roi_label(str(other.get("text", "")), labels))
                if not cleaned_first:
                    continue
                first_valid = _validate_value(cleaned_first, definition)
                merged_spans, merged_value = _try_extend_same_row_value(
                    other,
                    [pair[1] for pair in right_items[idx + 1:]],
                    cleaned_first,
                    first_valid,
                    definition,
                    schema_labels,
                    minimum_score,
                    char_type,
                )
                other_source_rank = 0 if str(other.get("recognition_source", "")) == source_name else 1
                if merged_value:
                    used_ids = tuple(int(s["id"]) for s in merged_spans)
                    consumed_roi_right_ids.update(used_ids)
                    used_score = min(float(s.get("score", 0.0)) for s in merged_spans)
                    roi_candidates.append((
                        other_source_rank, 0, 1.0 + dist, -used_score, int(other["id"]),
                        merged_value, list(anchor_ids) + list(used_ids), used_score, matched_label, used_ids,
                    ))
                elif first_valid:
                    score = float(other.get("score", 0.0))
                    v_id = int(other["id"])
                    roi_candidates.append((
                        other_source_rank, 0, 1.0 + dist, -score, v_id,
                        first_valid, list(anchor_ids) + [v_id], score, matched_label, (v_id,),
                    ))
            for dist, other in below_items:
                cleaned = _clean_adjacent_value(_strip_roi_label(str(other.get("text", "")), labels))
                val = _validate_value(cleaned, definition)
                if val:
                    score = float(other.get("score", 0.0))
                    v_id = int(other["id"])
                    other_source_rank = 0 if str(other.get("recognition_source", "")) == source_name else 1
                    roi_candidates.append((
                        other_source_rank, 0, 2.0 + dist, -score, v_id,
                        val, list(anchor_ids) + [v_id], score, matched_label, (v_id,),
                    ))

        # 2) Direct non-label spans (and tight same-row merged chains) inside the ROI.
        has_label_only = bool(label_only_ids)
        rows = _group_spans_by_row(non_label_value_spans)
        for row in rows:
            consumed_row_ids: set[int] = set()
            for idx, span in enumerate(row):
                if int(span["id"]) in consumed_row_ids:
                    continue
                raw = _strip_roi_label(str(span.get("text", "")), labels)
                if has_label_only:
                    raw = _clean_adjacent_value(raw)
                first_valid = _validate_value(raw, definition)
                if not first_valid and not labels:
                    after_colon = _extract_after_colon(raw)
                    if after_colon:
                        first_valid = _validate_value(after_colon, definition)
                        if first_valid:
                            raw = after_colon
                merged_spans, merged_value = _try_extend_same_row_value(
                    span,
                    row[idx + 1:],
                    raw,
                    first_valid,
                    definition,
                    schema_labels,
                    minimum_score,
                    char_type,
                )
                source_rank = 0 if str(span.get("recognition_source", "")) == source_name else 1
                if merged_value:
                    used_ids = tuple(int(s["id"]) for s in merged_spans)
                    consumed_row_ids.update(used_ids)
                    used_score = min(float(s.get("score", 0.0)) for s in merged_spans)
                    roi_candidates.append((
                        source_rank, 1, 0.0, -used_score, int(span["id"]),
                        merged_value, list(used_ids), used_score, "", used_ids,
                    ))
                elif first_valid:
                    score = float(span.get("score", 0.0))
                    v_id = int(span["id"])
                    roi_candidates.append((
                        source_rank, 1, 0.0, -score, v_id,
                        first_valid, [v_id], score, "", (v_id,),
                    ))

        if not roi_candidates:
            return None
        roi_candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]))
        best = roi_candidates[0]
        best_tier = best[1]
        best_value = best[5]
        best_score = best[7]
        best_value_ids = set(best[9])
        seen_alt_values: set[str] = set()
        alternatives = []
        for item in roi_candidates[1:]:
            if item[1] != best_tier:
                continue
            alt_value = item[5]
            alt_score = item[7]
            alt_value_ids = set(item[9])
            if alt_value == best_value or alt_value in seen_alt_values:
                continue
            if alt_value_ids.issubset(best_value_ids) or best_value_ids.issubset(alt_value_ids):
                continue
            if abs(alt_score - best_score) < 0.03:
                seen_alt_values.add(alt_value)
                alternatives.append({
                    "value": alt_value,
                    "span_ids": item[6],
                    "score": alt_score,
                    "relation": "fixed_roi",
                })
        return FieldEvidence(
            field_key=field_key,
            value=best_value,
            span_ids=best[6],
            score=best_score,
            relation="fixed_roi",
            label=best[8],
            alternatives=alternatives,
        )


def _spans_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    document = payload.get("document", payload)
    blocks = document.get("blocks", []) if isinstance(document, dict) else []
    result = []
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        item = dict(block)
        item["id"] = int(item.get("id", index + 1))
        item["line_id"] = int(item.get("line_id", index + 1))
        item["score"] = float(item.get("score", 0.0))
        item["normalized_box"] = item.get("normalized_box") or item.get("box") or [0, 0, 0, 0]
        result.append(item)
    return result


def _relation(label: dict[str, Any], value: dict[str, Any]) -> tuple[str, float]:
    left = _box(label)
    right = _box(value)
    label_height = max(1.0, left[3] - left[1])
    value_height = max(1.0, right[3] - right[1])
    max_height = max(label_height, value_height)
    min_height = min(label_height, value_height)
    left_cx = (left[0] + left[2]) / 2.0
    left_cy = (left[1] + left[3]) / 2.0
    right_cx = (right[0] + right[2]) / 2.0
    right_cy = (right[1] + right[3]) / 2.0
    overlap = max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    vertical_overlap = overlap / min_height
    center_y_delta = abs(left_cy - right_cy)
    same_row = (
        (label.get("line_id") == value.get("line_id") and vertical_overlap >= 0.20)
        or vertical_overlap >= 0.30
        or center_y_delta <= max_height * 0.65
    ) and center_y_delta <= max_height * 0.85
    right_tolerance = max_height
    if (
        same_row
        and right_cx > left_cx
        and right[2] > left[2]
        and right[0] >= left[2] - right_tolerance
    ):
        return "same_line_right", max(0.0, right[0] - left[2]) / 1000.0
    x_overlap = max(0.0, min(left[2], right[2]) - max(left[0], right[0]))
    if (
        right_cy > left[3]
        and right[1] >= left[3] - min_height * 0.35
        and x_overlap / max(1.0, min(left[2] - left[0], right[2] - right[0])) >= 0.25
    ):
        return "next_line_same_column", max(0.0, right[1] - left[3]) / 1000.0
    return "nearest", hypot(left_cx - right_cx, left_cy - right_cy) / 1000.0


def _validate_value(value: str, definition: dict[str, Any]) -> str:
    text = value.strip()
    if not text:
        return ""
    char_type = str(definition.get("char_type", "any"))
    if char_type == "digits" and not text.isdigit():
        return ""
    if char_type == "alnum" and not all(char.isascii() and char.isalnum() for char in text):
        return ""
    if char_type == "chinese":
        compact = "".join(text.split())
        if not compact or not all(_is_chinese_char(char) or char in "·•" for char in compact):
            return ""
        text = compact
    lengths = definition.get("lengths")
    if lengths and len(text) not in {int(length) for length in lengths}:
        return ""
    minimum = int(definition.get("min_length", 0))
    maximum = int(definition.get("max_length", 10000))
    if not minimum <= len(text) <= maximum:
        return ""
    pattern = str(definition.get("regex", "")).strip()
    if pattern:
        match = re.fullmatch(pattern, text)
        if match is None:
            return ""
        if match.lastindex:
            text = str(match.group(1) or "").strip()
            if not text:
                return ""
    return text


def _match_fixed_label(text: str, labels: list[str]) -> str:
    """Match a label only at the start and on a token boundary.

    This prevents a configured label such as ``姓名`` from matching
    ``姓名拼音`` while still accepting ``姓名：张三`` and a label-only span.
    """
    matched, _ = _match_label_with_suffix(text, labels, allow_digit_boundary=False)
    return matched


def _compact_with_map(text: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    positions: list[int] = []
    for index, ch in enumerate(text):
        if ch.isspace():
            continue
        chars.append(ch.casefold() if ch.isascii() else ch)
        positions.append(index)
    return "".join(chars), positions


def _match_label_with_suffix(
    text: str,
    labels: list[str],
    allow_digit_boundary: bool = True,
) -> tuple[str, str]:
    working = text.lstrip(_LEADING_NOISE).strip()
    if not working or not labels:
        return "", ""
    compact_text, positions = _compact_with_map(working)
    if not compact_text:
        return "", ""
    ordered_labels = sorted(
        (label for label in labels if label),
        key=lambda item: len(_compact_with_map(item)[0]),
        reverse=True,
    )
    for label in ordered_labels:
        compact_label, _ = _compact_with_map(label)
        if not compact_label or not compact_text.startswith(compact_label):
            continue
        end_index = positions[len(compact_label) - 1] + 1
        tail = working[end_index:]
        if not tail:
            return label, ""
        if tail[0].isspace() or tail[0] in _STRONG_SEPARATORS:
            return label, tail.lstrip(" \t" + _STRONG_SEPARATORS)
        if tail[0] in _WEAK_SEPARATORS:
            return label, tail[1:].lstrip(" \t" + _STRONG_SEPARATORS)
        if (
            allow_digit_boundary
            and not compact_label[-1].isdigit()
            and tail[0].isdigit()
            and ":" not in tail
            and "：" not in tail
        ):
            return label, tail.strip()
    return "", ""


def _clean_adjacent_value(value: str) -> str:
    return value.strip().lstrip(" \t" + _STRONG_SEPARATORS).strip()


def _extract_after_colon(value: str) -> str:
    for sep in ("：", ":"):
        if sep in value:
            candidate = value.rsplit(sep, 1)[1].strip()
            if candidate:
                return candidate
    return ""


def _is_chinese_char(char: str) -> bool:
    return ("\u4e00" <= char <= "\u9fff") or ("\u3400" <= char <= "\u4dbf")


def _is_generic_label_stub(text: str) -> bool:
    stripped = text.strip()
    if not stripped or stripped[-1] not in (":", "："):
        return False
    head = stripped.rstrip(" :：").strip()
    if not head or len(head) > 16 or head.isdigit():
        return False
    return True


def _is_barrier_label(text: str, schema_labels: list[str]) -> bool:
    if not text:
        return False
    if schema_labels:
        matched, _ = _match_label_with_suffix(text, schema_labels, allow_digit_boundary=False)
        if matched:
            return True
    return _is_generic_label_stub(text)


def _collect_schema_labels(field_schema: list[dict[str, Any]]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for definition in field_schema:
        if not isinstance(definition, dict) or not bool(definition.get("enabled", True)):
            continue
        for raw in definition.get("label_aliases", []):
            item = str(raw).strip()
            if item and item not in seen:
                seen.add(item)
                result.append(item)
    return result


def _same_row_tight_gap(first: dict[str, Any], second: dict[str, Any], max_gap_ratio: float = 1.2) -> bool:
    rel, _ = _relation(first, second)
    if rel != "same_line_right":
        return False
    b1 = _box(first)
    b2 = _box(second)
    max_h = max(1.0, b1[3] - b1[1], b2[3] - b2[1])
    min_h = max(1.0, min(b1[3] - b1[1], b2[3] - b2[1]))
    gap = b2[0] - b1[2]
    return -min_h * 0.5 <= gap <= max_h * max_gap_ratio


def _find_label_anchors(
    spans: list[dict[str, Any]],
    labels: list[str],
    label_min_score: float,
) -> list[tuple[dict[str, Any], list[int], str, str, dict[str, Any]]]:
    anchors: list[tuple[dict[str, Any], list[int], str, str, dict[str, Any]]] = []
    if not labels:
        return anchors
    matched_single_ids: set[int] = set()
    for span in spans:
        if float(span.get("score", 0.0)) < label_min_score:
            continue
        text = str(span.get("text", "")).strip()
        matched_label, suffix = _match_label_with_suffix(text, labels, allow_digit_boundary=True)
        if matched_label:
            matched_single_ids.add(int(span["id"]))
            anchors.append((span, [int(span["id"])], matched_label, suffix, span))

    # Also recover labels split across two tightly adjacent same-row spans (e.g. "患者" + "ID：").
    eligible = [span for span in spans if float(span.get("score", 0.0)) >= label_min_score]
    for first in eligible:
        first_id = int(first["id"])
        if first_id in matched_single_ids:
            continue
        first_text = str(first.get("text", "")).strip()
        if not first_text or any(sep in first_text for sep in (":", "：")):
            continue
        for second in eligible:
            second_id = int(second["id"])
            if second_id == first_id or second_id in matched_single_ids:
                continue
            if not _same_row_tight_gap(first, second, max_gap_ratio=1.2):
                continue
            combined_text = "%s %s" % (first_text, str(second.get("text", "")).strip())
            matched_label, suffix = _match_label_with_suffix(combined_text, labels, allow_digit_boundary=True)
            if not matched_label:
                continue
            b1, b2 = _box(first), _box(second)
            merged_span = {
                "id": second_id,
                "line_id": second.get("line_id", first.get("line_id", 0)),
                "score": min(float(first.get("score", 0.0)), float(second.get("score", 0.0))),
                "normalized_box": [min(b1[0], b2[0]), min(b1[1], b2[1]), max(b1[2], b2[2]), max(b1[3], b2[3])],
                "recognition_source": second.get("recognition_source", ""),
            }
            anchors.append((merged_span, [first_id, second_id], matched_label, suffix, second))
            break
    return anchors


def _join_value_tokens(tokens: list[str], char_type: str) -> str:
    if not tokens:
        return ""
    if char_type in ("digits", "alnum", "chinese"):
        return "".join(tokens)
    result = tokens[0]
    for token in tokens[1:]:
        if not token:
            continue
        prev_char = result[-1]
        next_char = token[0]
        if prev_char.isascii() and prev_char.isalpha() and next_char.isascii() and next_char.isalpha():
            result = "%s %s" % (result, token)
        else:
            result = "%s%s" % (result, token)
    return result


def _script_kind(text: str) -> str:
    compact = "".join(text.split())
    if not compact:
        return "other"
    if all(_is_chinese_char(ch) or ch in "·•" for ch in compact):
        return "chinese"
    if all(ch.isascii() and ch.isalnum() for ch in compact):
        return "alnum"
    return "other"


def _try_extend_same_row_value(
    first_span: dict[str, Any],
    following_spans: list[dict[str, Any]],
    first_text: str,
    first_valid: str,
    definition: dict[str, Any],
    schema_labels: list[str],
    minimum_score: float,
    char_type: str,
) -> tuple[list[dict[str, Any]], str]:
    if not following_spans or not first_text:
        return [], ""
    chain = [first_span]
    tokens = [first_text]
    best_chain: list[dict[str, Any]] = []
    best_value = ""
    prev = first_span
    first_script = _script_kind(first_text)
    max_gap_ratio = 1.2 if (not first_valid or char_type in ("digits", "alnum", "chinese")) else 0.9
    for nxt in following_spans:
        if float(nxt.get("score", 0.0)) < minimum_score:
            break
        nxt_raw = str(nxt.get("text", "")).strip()
        if _is_barrier_label(nxt_raw, schema_labels):
            break
        if not _same_row_tight_gap(prev, nxt, max_gap_ratio=max_gap_ratio):
            break
        nxt_clean = _clean_adjacent_value(nxt_raw)
        if not nxt_clean:
            prev = nxt
            continue
        if first_valid and char_type == "any":
            nxt_script = _script_kind(nxt_clean)
            if first_script == "other" or nxt_script != first_script:
                break
        chain.append(nxt)
        tokens.append(nxt_clean)
        prev = nxt
        joined = _join_value_tokens(tokens, char_type)
        validated = _validate_value(joined, definition)
        if validated:
            best_chain = list(chain)
            best_value = validated
    return best_chain, best_value


def _group_spans_by_row(spans: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: ((_box(s)[1] + _box(s)[3]) / 2.0, _box(s)[0], int(s["id"])))
    rows: list[list[dict[str, Any]]] = []
    for span in ordered:
        box = _box(span)
        cy = (box[1] + box[3]) / 2.0
        h = max(1.0, box[3] - box[1])
        placed = False
        for row in rows:
            ref = _box(row[0])
            ref_cy = (ref[1] + ref[3]) / 2.0
            ref_h = max(1.0, ref[3] - ref[1])
            overlap = max(0.0, min(box[3], ref[3]) - max(box[1], ref[1])) / min(h, ref_h)
            if overlap >= 0.30 or abs(cy - ref_cy) <= max(h, ref_h) * 0.65:
                row.append(span)
                placed = True
                break
        if not placed:
            rows.append([span])
    for row in rows:
        row.sort(key=lambda s: (_box(s)[0], int(s["id"])))
    return rows


def _normalize_roi(roi: Any) -> Optional[tuple[float, float, float, float]]:
    if not roi:
        return None
    if not isinstance(roi, (list, tuple)) or len(roi) != 4:
        raise ValidationError("ROI must contain four normalized coordinates")
    coords = [float(item) for item in roi]
    if max(coords) <= 1.0:
        coords = [item * 1000.0 for item in coords]
    return (coords[0], coords[1], coords[2], coords[3])


def _inside_roi(span: dict[str, Any], roi: Any) -> bool:
    normalized = _normalize_roi(roi)
    if normalized is None:
        return True
    box = _box(span)
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    if normalized[0] <= cx <= normalized[2] and normalized[1] <= cy <= normalized[3]:
        return True
    span_area = max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])
    if span_area <= 0.0:
        return False
    inter_w = max(0.0, min(box[2], normalized[2]) - max(box[0], normalized[0]))
    inter_h = max(0.0, min(box[3], normalized[3]) - max(box[1], normalized[1]))
    return (inter_w * inter_h) / span_area >= 0.5


def _strip_roi_label(value: str, labels: list[str]) -> str:
    text = " ".join(value.split()).strip()
    if not text or not labels:
        return text
    matched, suffix = _match_label_with_suffix(text, labels, allow_digit_boundary=True)
    if matched:
        return suffix
    compact_text, positions = _compact_with_map(text)
    ordered_labels = sorted(
        (label for label in labels if label),
        key=lambda item: len(_compact_with_map(item)[0]),
        reverse=True,
    )
    for label in ordered_labels:
        compact_label, _ = _compact_with_map(label)
        if not compact_label:
            continue
        pos = compact_text.find(compact_label)
        if pos < 0:
            continue
        end_index = positions[pos + len(compact_label) - 1] + 1
        tail = text[end_index:]
        if not tail:
            return ""
        if tail[0].isspace() or tail[0] in _STRONG_SEPARATORS:
            return tail.lstrip(" \t" + _STRONG_SEPARATORS)
        if tail[0] in _WEAK_SEPARATORS:
            return tail[1:].lstrip(" \t" + _STRONG_SEPARATORS)
    return text


def _box(span: dict[str, Any]) -> list[float]:
    value = span.get("normalized_box", [0, 0, 0, 0])
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return [0.0, 0.0, 0.0, 0.0]
    return [float(item) for item in value]
