import json
import threading
import unittest
import urllib.request

from app import NOTES, make_server


class NotesTest(unittest.TestCase):
    def setUp(self) -> None:
        NOTES.clear()
        self.server = make_server()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_a_note_is_stored_and_listed(self) -> None:
        request = urllib.request.Request(f"{self.url}/notes", json.dumps({"text": "milk"}).encode(), method="POST")
        with urllib.request.urlopen(request) as response:
            self.assertEqual(response.status, 201)
        with urllib.request.urlopen(f"{self.url}/notes") as response:
            self.assertEqual(json.loads(response.read()), [{"text": "milk"}])


if __name__ == "__main__":
    unittest.main()
