"""Module-qualified receiver: `s: qualified_store.Store` then
`s.create()` resolves through the module binding to Store.create."""


import qualified_store


def make(s: qualified_store.Store):
    return s.create()


make(qualified_store.Store())
