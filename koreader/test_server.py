"""The real eShelf server with made-up books, for test_plugin.sh. Writes its port to the file it is given."""
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import etch
import server
import test_server as ts

server.STATE = Path(tempfile.mkdtemp())
server.Handler.log_message = lambda *a: None
server.DRAW_SECONDS = 12
draw = etch.draw
etch.draw = lambda cover, style: draw(cover, style, 3000, 3)
ts.LIBRARIES["E"] += [ts.book(f"big{n}") for n in range(6)]  # enough for three screens at once
fake, address = ts.start(ts.FakeAudiobookshelf)
app, url = ts.start(server.Handler)
app.group = server.Group(server.Shelf(address, "s3cret"), "Ebooks", 0.4)
app.group.refresh()
Path(sys.argv[1]).write_text(str(app.server_port))
threading.Event().wait(180)
