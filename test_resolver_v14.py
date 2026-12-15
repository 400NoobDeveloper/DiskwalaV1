import json
import unittest

from unittest.mock import patch

from handlers import resolver


class ResolverV14Tests(unittest.TestCase):

    SHARE = "https://diskwala.com/share/example"

    BASE = "https://diskwala.com/api/file/temp_info"

    URL = "https://cdn.example.com/files/movie.mp4"

    def extract(self, payload):
        return resolver._v14_extract_metadata(
            payload,
            self.SHARE,
            self.BASE,
        )

    @patch("handlers.download._check_url", return_value=None)
    def test_original_download_url(self, mock_check):

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
                "downloadUrl": self.URL,
            }
        }

        result = self.extract(payload)

        self.assertTrue(result)
        self.assertEqual(result[0]["url"], self.URL)

    @patch("handlers.download._check_url", return_value=None)
    def test_separate_download_field(self, mock_check):

        payload = {
            "data": {
                "fileInfo": {
                    "name": "movie.mp4",
                    "size": 123456,
                },
                "downloadUrl": self.URL,
            }
        }

        result = self.extract(payload)

        self.assertTrue(result)
        self.assertEqual(result[0]["url"], self.URL)

    @patch("handlers.download._check_url", return_value=None)
    def test_nested_download_array(self, mock_check):

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
                "downloads": [
                    {
                        "href": self.URL
                    }
                ],
            }
        }

        result = self.extract(payload)

        self.assertTrue(result)
        self.assertEqual(result[0]["url"], self.URL)

    @patch("handlers.download._check_url", return_value=None)
    def test_json_string_download(self, mock_check):

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
                "downloadInfo": json.dumps({
                    "directDownloadUrl": self.URL
                }),
            }
        }

        result = self.extract(payload)

        self.assertTrue(result)
        self.assertEqual(result[0]["url"], self.URL)

    @patch("handlers.download._check_url", return_value=None)
    def test_signed_url(self, mock_check):

        signed = (
            self.URL
            + "?signature=abc%2F123%3D&expires=9999999999"
        )

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
            },
            "signed_download_url": signed,
        }

        result = self.extract(payload)

        self.assertTrue(result)
        self.assertEqual(result[0]["url"], signed)

    @patch("handlers.download._check_url", return_value=None)
    def test_case_insensitive_field(self, mock_check):

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
                "DOWNLOAD_URL": self.URL,
            }
        }

        result = self.extract(payload)

        self.assertTrue(result)
        self.assertEqual(result[0]["url"], self.URL)

    @patch("handlers.download._check_url", return_value=None)
    def test_relative_url(self, mock_check):

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
            },
            "downloadPath": "/downloads/movie.mp4",
        }

        result = self.extract(payload)

        self.assertTrue(result)

        self.assertEqual(
            result[0]["url"],
            "https://diskwala.com/downloads/movie.mp4",
        )

    def test_no_download_url(self):

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
            }
        }

        result = self.extract(payload)

        self.assertEqual(result, [])

    def test_thumbnail_is_not_download(self):

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
                "thumbnailUrl": (
                    "https://cdn.example.com/thumb/movie.jpg"
                ),
            }
        }

        result = self.extract(payload)

        self.assertEqual(result, [])

    def test_reject_javascript(self):

        payload = {
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
                "downloadUrl": "javascript:alert(1)",
            }
        }

        result = self.extract(payload)

        self.assertEqual(result, [])

    def test_unsuccessful_metadata(self):

        payload = {
            "success": False,
            "fileInfo": {
                "name": "movie.mp4",
                "size": 123456,
            },
            "downloadUrl": self.URL,
        }

        result = self.extract(payload)

        self.assertEqual(result, [])

    def test_ambiguous_files(self):

        payload = {
            "files": [
                {
                    "name": "first.mp4",
                    "size": 123456,
                },
                {
                    "name": "second.mp4",
                    "size": 654321,
                },
            ],
            "downloadUrl": self.URL,
        }

        result = self.extract(payload)

        self.assertEqual(result, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
