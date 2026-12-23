"""The unit tests. Run them all: python -m unittest discover -s tests -t ."""
import socketserver

# closing a server waits for its loop to look up, every half a second by default: most of what these tests took
socketserver.BaseServer.serve_forever.__defaults__ = (0.02,)
