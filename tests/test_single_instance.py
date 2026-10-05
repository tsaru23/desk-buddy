"""多重起動ガードのテスト.

自動起動のロガーが常駐したままマスコットを起動すると、2 つの SensorHub が
同じ SQLite に書き込んでイベントが二重記録される。それを防ぐのがこの層。
"""

from __future__ import annotations

import uuid

import pytest

from desk_buddy.single_instance import AlreadyRunningError, SingleInstance


@pytest.fixture()
def name() -> str:
    # 実際に動いている desk-buddy と衝突しないよう毎回別名を使う
    return rf"Local\desk-buddy-test-{uuid.uuid4().hex}"


def test_second_acquire_is_refused(name: str) -> None:
    first = SingleInstance(name)
    first.acquire()
    try:
        with pytest.raises(AlreadyRunningError):
            SingleInstance(name).acquire()
    finally:
        first.release()


def test_lock_is_reusable_after_release(name: str) -> None:
    a = SingleInstance(name)
    a.acquire()
    a.release()

    b = SingleInstance(name)
    b.acquire()          # 解放後は取り直せること
    b.release()


def test_context_manager_releases_on_exception(name: str) -> None:
    with pytest.raises(ValueError):
        with SingleInstance(name):
            raise ValueError("boom")

    # 例外で抜けてもロックが残っていないこと
    after = SingleInstance(name)
    after.acquire()
    after.release()


def test_different_names_do_not_collide(name: str) -> None:
    a = SingleInstance(name)
    b = SingleInstance(name + "-other")
    a.acquire()
    try:
        b.acquire()      # 別名なので取れる
        b.release()
    finally:
        a.release()


def test_release_is_idempotent(name: str) -> None:
    s = SingleInstance(name)
    s.acquire()
    s.release()
    s.release()          # 二度呼んでも落ちないこと
