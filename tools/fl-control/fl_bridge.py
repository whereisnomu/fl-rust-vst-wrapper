# name=FL Control Local
"""Optional FL Studio MIDI controller script. Install manually in a test profile."""
import json
import os
import time

_last_poll = 0.0


def poll(directory, transport):
    """Claim one request. The directory must be dedicated to this bridge."""
    request = os.path.join(directory, "request.json")
    claimed = os.path.join(directory, "claimed.json")
    response = os.path.join(directory, "response.json")
    if os.path.exists(claimed):
        return
    try:
        os.rename(request, claimed)
    except OSError:
        return
    token = None
    try:
        with open(claimed, "r", encoding="utf-8") as f:
            data = f.read(4097)
        if len(data) > 4096:
            raise ValueError("Request too large")
        obj = json.loads(data)
        token = obj.get("id")
        if not isinstance(token, str) or len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
            raise ValueError("Invalid request id")
        action = obj.get("action")
        if action == "play":
            transport.start()
        elif action == "stop":
            transport.stop()
        elif action != "status":
            raise ValueError("Unknown action")
        result = {"id": token, "ok": True, "playing": bool(transport.isPlaying())}
    except Exception as exc:
        result = {"id": token, "ok": False, "error": str(exc)}
    try:
        temp = os.path.join(directory, "response.tmp")
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(result, f)
        os.replace(temp, response)
    finally:
        os.remove(claimed)


def OnIdle():
    global _last_poll
    now = time.monotonic()
    if now - _last_poll < 0.1:
        return
    _last_poll = now
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return
    directory = os.path.join(local, "FlControlBridge")
    if not os.path.isdir(directory):
        return
    try:
        import transport
        poll(directory, transport)
    except (OSError, ImportError):
        pass
