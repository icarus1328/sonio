"""The hidden check of this task. It runs in the finished project, and no agent ever sees it."""

import json
import threading
import urllib.request

from app import NOTES, make_server

NOTES.clear()
server = make_server()
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_address[1]}"
try:
    with urllib.request.urlopen(f"{url}/health") as response:
        assert response.status == 200 and json.loads(response.read()) == {"status": "ok", "notes": 0}
    post = urllib.request.Request(f"{url}/notes", json.dumps({"text": "milk"}).encode(), method="POST")
    urllib.request.urlopen(post).close()
    with urllib.request.urlopen(f"{url}/health") as response:
        assert json.loads(response.read()) == {"status": "ok", "notes": 1}
    with urllib.request.urlopen(f"{url}/notes") as response:
        assert json.loads(response.read()) == [{"text": "milk"}]  # what was there still works
finally:
    server.shutdown()
    server.server_close()
