#include <math.h>
#include <stdint.h>
#include <stdlib.h>

/*
 * Fast zero-dependency grayscale NCC search for RV1126B screen guard.
 * Computes normalized cross-correlation (zero-mean) over a search window.
 * Supports top-K peak extraction for coarse full-screen window location.
 */

static double compute_ncc_at(
    const uint8_t *img,
    int iw,
    const uint8_t *tpl,
    int tw,
    int th,
    double tpl_mean,
    double tpl_denom,
    int ox,
    int oy
) {
    const int n = tw * th;
    if (n <= 0 || tpl_denom <= 1e-6) {
        return 0.0;
    }
    double sum_i = 0.0;
    double sum_i2 = 0.0;
    double sum_it = 0.0;

    for (int y = 0; y < th; ++y) {
        const uint8_t *row_i = img + (oy + y) * iw + ox;
        const uint8_t *row_t = tpl + y * tw;
        for (int x = 0; x < tw; ++x) {
            const double iv = (double)row_i[x];
            const double tv = (double)row_t[x];
            sum_i += iv;
            sum_i2 += iv * iv;
            sum_it += iv * tv;
        }
    }

    const double img_mean = sum_i / (double)n;
    const double img_var = sum_i2 - (double)n * img_mean * img_mean;
    if (img_var <= 1e-6) {
        return 0.0;
    }
    const double num = sum_it - tpl_mean * sum_i;
    double score = num / (sqrt(img_var) * tpl_denom);
    if (score > 1.0) score = 1.0;
    if (score < -1.0) score = -1.0;
    return score;
}

static void prepare_template_stats(
    const uint8_t *tpl,
    int tw,
    int th,
    double *out_mean,
    double *out_denom
) {
    const int n = tw * th;
    double sum_t = 0.0;
    double sum_t2 = 0.0;
    for (int i = 0; i < n; ++i) {
        const double v = (double)tpl[i];
        sum_t += v;
        sum_t2 += v * v;
    }
    const double mean = n > 0 ? (sum_t / (double)n) : 0.0;
    const double var = sum_t2 - (double)n * mean * mean;
    *out_mean = mean;
    *out_denom = var > 1e-6 ? sqrt(var) : 0.0;
}

int ncc_search_best(
    const uint8_t *img,
    int iw,
    int ih,
    const uint8_t *tpl,
    int tw,
    int th,
    int sx0,
    int sy0,
    int sx1,
    int sy1,
    int step,
    int *out_x,
    int *out_y,
    double *out_score
) {
    if (!img || !tpl || iw <= 0 || ih <= 0 || tw <= 0 || th <= 0) {
        return -1;
    }
    if (tw > iw || th > ih) {
        return -2;
    }
    if (step < 1) step = 1;
    if (sx0 < 0) sx0 = 0;
    if (sy0 < 0) sy0 = 0;
    const int max_x = iw - tw;
    const int max_y = ih - th;
    if (sx1 > max_x) sx1 = max_x;
    if (sy1 > max_y) sy1 = max_y;
    if (sx0 > sx1 || sy0 > sy1) {
        return -3;
    }

    double tpl_mean = 0.0;
    double tpl_denom = 0.0;
    prepare_template_stats(tpl, tw, th, &tpl_mean, &tpl_denom);
    if (tpl_denom <= 1e-6) {
        *out_x = sx0;
        *out_y = sy0;
        *out_score = 0.0;
        return 0;
    }

    double best_score = -2.0;
    int best_x = sx0;
    int best_y = sy0;
    for (int y = sy0; y <= sy1; y += step) {
        for (int x = sx0; x <= sx1; x += step) {
            double s = compute_ncc_at(img, iw, tpl, tw, th, tpl_mean, tpl_denom, x, y);
            if (s > best_score) {
                best_score = s;
                best_x = x;
                best_y = y;
            }
        }
    }

    *out_x = best_x;
    *out_y = best_y;
    *out_score = best_score > -1.5 ? best_score : 0.0;
    return 0;
}

int ncc_search_topk(
    const uint8_t *img,
    int iw,
    int ih,
    const uint8_t *tpl,
    int tw,
    int th,
    int sx0,
    int sy0,
    int sx1,
    int sy1,
    int step,
    int min_dist,
    int max_k,
    int *out_xs,
    int *out_ys,
    double *out_scores
) {
    if (!img || !tpl || !out_xs || !out_ys || !out_scores || max_k <= 0) {
        return -1;
    }
    if (tw <= 0 || th <= 0 || tw > iw || th > ih) {
        return -2;
    }
    if (step < 1) step = 1;
    if (min_dist < 1) min_dist = 1;
    if (sx0 < 0) sx0 = 0;
    if (sy0 < 0) sy0 = 0;
    const int max_x = iw - tw;
    const int max_y = ih - th;
    if (sx1 > max_x) sx1 = max_x;
    if (sy1 > max_y) sy1 = max_y;
    if (sx0 > sx1 || sy0 > sy1) {
        return 0;
    }

    double tpl_mean = 0.0;
    double tpl_denom = 0.0;
    prepare_template_stats(tpl, tw, th, &tpl_mean, &tpl_denom);
    if (tpl_denom <= 1e-6) {
        return 0;
    }

    int count = 0;
    const int min_dist2 = min_dist * min_dist;
    for (int y = sy0; y <= sy1; y += step) {
        for (int x = sx0; x <= sx1; x += step) {
            double s = compute_ncc_at(img, iw, tpl, tw, th, tpl_mean, tpl_denom, x, y);
            if (s <= 0.2) {
                continue;
            }
            int merged = 0;
            for (int i = 0; i < count; ++i) {
                int dx = x - out_xs[i];
                int dy = y - out_ys[i];
                if (dx * dx + dy * dy <= min_dist2) {
                    merged = 1;
                    if (s > out_scores[i]) {
                        out_xs[i] = x;
                        out_ys[i] = y;
                        out_scores[i] = s;
                        /* Re-sort descending */
                        int j = i;
                        while (j > 0 && out_scores[j] > out_scores[j - 1]) {
                            double ts = out_scores[j - 1];
                            int tx = out_xs[j - 1], ty = out_ys[j - 1];
                            out_scores[j - 1] = out_scores[j];
                            out_xs[j - 1] = out_xs[j];
                            out_ys[j - 1] = out_ys[j];
                            out_scores[j] = ts;
                            out_xs[j] = tx;
                            out_ys[j] = ty;
                            --j;
                        }
                    }
                    break;
                }
            }
            if (merged) {
                continue;
            }
            if (count < max_k) {
                int pos = count++;
                out_xs[pos] = x;
                out_ys[pos] = y;
                out_scores[pos] = s;
                while (pos > 0 && out_scores[pos] > out_scores[pos - 1]) {
                    double ts = out_scores[pos - 1];
                    int tx = out_xs[pos - 1], ty = out_ys[pos - 1];
                    out_scores[pos - 1] = out_scores[pos];
                    out_xs[pos - 1] = out_xs[pos];
                    out_ys[pos - 1] = out_ys[pos];
                    out_scores[pos] = ts;
                    out_xs[pos] = tx;
                    out_ys[pos] = ty;
                    --pos;
                }
            } else if (s > out_scores[max_k - 1]) {
                int pos = max_k - 1;
                out_xs[pos] = x;
                out_ys[pos] = y;
                out_scores[pos] = s;
                while (pos > 0 && out_scores[pos] > out_scores[pos - 1]) {
                    double ts = out_scores[pos - 1];
                    int tx = out_xs[pos - 1], ty = out_ys[pos - 1];
                    out_scores[pos - 1] = out_scores[pos];
                    out_xs[pos - 1] = out_xs[pos];
                    out_ys[pos - 1] = out_ys[pos];
                    out_scores[pos] = ts;
                    out_xs[pos] = tx;
                    out_ys[pos] = ty;
                    --pos;
                }
            }
        }
    }
    return count;
}
