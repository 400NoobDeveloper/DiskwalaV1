import unittest

from diskwala_resolver import (
    InvalidDiskWalaUrl,
    _find_file_info,
    _public_media_url,
    normalize_share_url,
    safe_filename,
)


class DiskWalaResolverTests(unittest.TestCase):
    def test_valid_share_url_is_canonicalized(self):
        value = "https://www.diskwala.com/app/abc123DEF?source=test"
        self.assertEqual(
            normalize_share_url(value),
            "https://diskwala.com/app/abc123DEF",
        )

    def test_lookalike_domain_is_rejected(self):
        with self.assertRaises(InvalidDiskWalaUrl):
            normalize_share_url(
                "https://diskwala.com.example.org/app/abc123DEF"
            )

    def test_non_share_path_is_rejected(self):
        with self.assertRaises(InvalidDiskWalaUrl):
            normalize_share_url("https://diskwala.com/login")

    def test_nested_file_info_is_found(self):
        payload = {
            "data": {
                "result": {
                    "fileInfo": {
                        "name": "sample.mp4",
                        "size": 12345,
                        "url": "https://cdn.example.com/sample.mp4",
                    }
                }
            }
        }
        info = _find_file_info(payload)
        self.assertIsNotNone(info)
        self.assertEqual(info["name"], "sample.mp4")
        self.assertEqual(info["size"], 12345)

    def test_unsafe_filename_is_sanitized(self):
        result = safe_filename("../../My test: video.mp4")
        self.assertNotIn("/", result)
        self.assertNotIn("..", result)
        self.assertTrue(result.endswith(".mp4"))

    def test_private_and_non_https_media_are_rejected(self):
        self.assertIsNone(_public_media_url("http://cdn.example.com/a.mp4"))
        self.assertIsNone(_public_media_url("https://127.0.0.1/a.mp4"))
        self.assertIsNone(_public_media_url("file:///tmp/a.mp4"))

    def test_public_https_media_is_accepted(self):
        url = "https://cdn.example.com/public/video.mp4?signature=test"
        self.assertEqual(_public_media_url(url), url)


if __name__ == "__main__":
    unittest.main()
