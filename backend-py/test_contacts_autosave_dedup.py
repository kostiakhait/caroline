"""The notebook is filled from mail: new addresses become contacts of the personal book, known and deleted ones do not, with no model.
Run: python -m pytest test_contacts_autosave_dedup.py -q"""
import asyncio

from app.plugins import contacts_plugin as cp


class _Book:
    def __init__(self, index=None):
        self.index, self.lists = index or {}, 0

    async def with_session(self, fn):
        return await fn("s")


def _setup(monkeypatch, index):
    book = _Book(index)
    saved = []

    async def listing(session):
        book.lists += 1
        return book.index

    async def create(session, name, emails=None, **kw):
        saved.append((name, emails[0]["value"]))
        return {}

    monkeypatch.setattr(cp, "_sessions", book)
    monkeypatch.setattr(cp, "_list_index", listing)
    monkeypatch.setattr(cp, "create_contact", create)
    monkeypatch.setattr(cp, "_in_book", set())
    return book, saved


def test_new_addresses_are_added_known_deleted_and_own_ones_are_not(monkeypatch):
    book, saved = _setup(monkeypatch, {"1": {"name": "Ann", "emails": [{"value": "Anna@x.org"}]},
                                       "2": {"name": "Gone", "deleted": True, "emails": [{"value": "gone@x.org"}]}})
    asyncio.run(cp.upsert_contacts_from_emails([("Anna X", "anna@x.org"), ("", "gone@x.org"), ("Bob", "bob@x.org"),
                                                (None, "me@navlink.net"), ("", "carl@x.org"), ("Bob again", "BOB@x.org")],
                                               exclude={"me@navlink.net"}))
    assert saved == [("Bob", "bob@x.org"), ("carl@x.org", "carl@x.org")]


def test_a_known_address_does_not_list_the_book_again(monkeypatch):
    book, saved = _setup(monkeypatch, {})
    asyncio.run(cp.upsert_contacts_from_emails([("Bob", "bob@x.org")]))
    asyncio.run(cp.upsert_contacts_from_emails([("Bob", "bob@x.org")]))
    assert book.lists == 1 and len(saved) == 1


def test_a_failure_is_swallowed(monkeypatch):
    book, saved = _setup(monkeypatch, {})

    async def broken(session):
        raise RuntimeError("down")
    monkeypatch.setattr(cp, "_list_index", broken)
    asyncio.run(cp.upsert_contacts_from_emails([("Bob", "bob@x.org")]))
