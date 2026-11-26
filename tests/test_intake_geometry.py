import unittest
from gadget_msc_printer.intake.geometry import capture_overlay


class OverlayTests(unittest.TestCase):
    def test_projection_uses_the_capture_transform_and_never_includes_text(self):
        raw = dict(capture_id='one', source={'recognition_to_frame':[2,0,10,0,3,20,0,0,1]}, image_size=[100,50],
                   ocr=[{'text':'private', 'box':[1,2,5,6]}])
        result = capture_overlay(raw, 'one')
        self.assertEqual(result['capture_roi'], [[10,20],[210,20],[210,170],[10,170]])
        self.assertEqual(result['ocr_polygons'][0][0], [12,26])
        self.assertNotIn('private', str(result))
        self.assertFalse(capture_overlay(raw, 'other')['ocr_polygons'])

    def test_invalid_projection_is_suppressed(self):
        raw = dict(capture_id='one', recognition_to_frame=[0]*9, image_size=[100,50], ocr=[])
        self.assertEqual(capture_overlay(raw, 'one'), {'capture_roi': [], 'ocr_polygons': []})


if __name__ == '__main__': unittest.main()
