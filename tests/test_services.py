"""The real services and their --mock stand-ins expose the same methods as the Protocols."""

import inspect

import pytest

from spinzero.ma_client import MAService
from spinzero.mock import MockMA, MockSendspin
from spinzero.sendspin_client import SendspinService
from spinzero.services import Remote, Speaker


def _methods(cls: type) -> dict[str, inspect.Signature]:
    return {
        name: inspect.signature(fn)
        for name, fn in inspect.getmembers(cls, inspect.isfunction)
        if not name.startswith("_")
    }


@pytest.mark.parametrize(
    ("protocol", "impl"),
    [(Speaker, SendspinService), (Speaker, MockSendspin), (Remote, MAService), (Remote, MockMA)],
    ids=lambda c: c.__name__,
)
def test_service_matches_its_protocol(protocol: type, impl: type) -> None:
    wanted, have = _methods(protocol), _methods(impl)
    assert set(wanted) <= set(have), f"{impl.__name__} lacks {sorted(set(wanted) - set(have))}"
    for name, sig in wanted.items():
        assert have[name] == sig, f"{impl.__name__}.{name}{have[name]} differs from {protocol.__name__}.{name}{sig}"
        assert inspect.iscoroutinefunction(getattr(impl, name)) == inspect.iscoroutinefunction(getattr(protocol, name)), name
