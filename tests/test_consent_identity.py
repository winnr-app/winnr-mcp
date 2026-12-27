"""Who may approve a connection (it mints an API token that outlives the session)."""

import sys
import time
import types

import pytest

from winnr_mcp.remote.firebase_auth import FirebaseAuth


class Doc:
    def __init__(self, data):
        self.data = data

    exists = property(lambda self: self.data is not None)

    def to_dict(self):
        return self.data


class Db:
    def __init__(self, user, account):
        self.docs = {"users": user, "accounts": account}

    def collection(self, name):
        data = self.docs[name]
        return types.SimpleNamespace(document=lambda _id: types.SimpleNamespace(get=lambda: Doc(data)))


@pytest.fixture
def approve(monkeypatch):
    def run(claims=None, user=None, account=None, auth_user=None):
        def get_user(_uid):
            if isinstance(auth_user, Exception):
                raise auth_user
            return auth_user or types.SimpleNamespace(disabled=False, tokens_valid_after_timestamp=0)

        fake = types.ModuleType("firebase_admin")
        fake.auth = types.SimpleNamespace(
            verify_id_token=lambda _t, check_revoked=False: {"uid": "u1", "iat": time.time() - 60, **(claims or {})},
            get_user=get_user,
        )
        monkeypatch.setitem(sys.modules, "firebase_admin", fake)
        fb = FirebaseAuth()
        fb._db = Db({"account_id": "a1", **(user or {})}, account or {})
        return fb.identify("token")

    return run


def test_ordinary_user_and_lookup_outage(approve):
    assert approve().account_id == "a1"
    assert approve(auth_user=RuntimeError("outage")).account_id == "a1"
    assert approve(account={"account_type": "sub_account"}).account_id == "a1"


@pytest.mark.parametrize("case", [
    {"claims": {"is_impersonation": True}},
    {"user": {"is_disabled": True}},
    {"auth_user": types.SimpleNamespace(disabled=True, tokens_valid_after_timestamp=0)},
    {"auth_user": types.SimpleNamespace(disabled=False, tokens_valid_after_timestamp=time.time() * 1000)},
    {"account": {"status": "suspended"}},
    {"account": {"status": "deleted"}},
    {"account": {"account_type": "sub_account", "feature_flags": {"api_access": False}}},
])
def test_refused(approve, case):
    with pytest.raises(ValueError):
        approve(**case)
