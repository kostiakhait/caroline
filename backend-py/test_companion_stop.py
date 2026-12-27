"""The phone's Stop: an inbox entry {"stop": true} stops the tab, in the order the phone sent things.
Run: python test_companion_stop.py"""
import asyncio

from app.plugins import companion_api as api


def main() -> None:
    inbox = {
        "c": {"text": "after", "ts": 3},
        "b": {"stop": True, "ts": 2},
        "a": {"text": "before", "ts": 1},
    }
    seen: list = []
    deleted: list = []

    async def get_all_mine(_path):
        return dict(inbox)

    async def delete(path):
        deleted.append(path.rsplit("/", 1)[-1])

    api.get_all_mine = get_all_mine
    api._safe_delete = delete
    api._injected_inbox_msg_ids.clear()
    import tempfile
    workspace = tempfile.mkdtemp(prefix="companion-stop-")
    asyncio.run(api._drain_inbox(workspace, lambda _t, text, _a: seen.append(text) or True, ["1"], lambda t: seen.append("STOP " + t)))
    assert seen == ["before", "STOP 1", "after"], seen
    assert deleted == ["a", "b", "c"], deleted
    print("ok")


if __name__ == "__main__":
    main()
