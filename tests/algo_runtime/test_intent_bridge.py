from types import SimpleNamespace

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()



class FakeSessionQuery:
    def __init__(self, session_obj):
        self.session_obj = session_obj

    def filter_by(self, **kwargs):
        return self

    def first(self):
        return self.session_obj


class FakeSessionFactory:
    def __init__(self, session_obj):
        self.session_obj = session_obj

    def __call__(self):
        return SimpleNamespace(query=lambda model: FakeSessionQuery(self.session_obj), close=lambda: None)


class FakeOrdersService:
    async def place_order(self, kite, req, corr_id, idempotency_key=None, session_id=None, response=None, **kwargs):
        return SimpleNamespace(model_dump=lambda mode=None: {"order_id": "OID-123", "session_id": session_id, "idempotency_key": idempotency_key})

    async def place_basket(self, kite, req, corr_id, session_id=None, idempotency_key=None, response=None, **kwargs):
        return SimpleNamespace(model_dump=lambda mode=None: {"status": "success", "session_id": session_id, "idempotency_key": idempotency_key})
