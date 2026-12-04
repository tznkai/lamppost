# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The admin policy in the core, and the surface kinds the chat port addresses."""

from __future__ import annotations

import typing

from lamppost.domain.policy import Admins
from lamppost.ports import ActorRef, SurfaceRef


def _admin(user_id: str) -> ActorRef:
    return ActorRef("fluxer", user_id)


def test_is_admin_matches_an_actor_in_the_set():
    admins = Admins(frozenset({_admin("1001"), _admin("1002")}))
    assert admins.is_admin(_admin("1001"))
    assert admins.is_admin(_admin("1002"))


def test_is_admin_refuses_an_actor_outside_the_set():
    admins = Admins(frozenset({_admin("1001")}))
    assert not admins.is_admin(_admin("2001"))


def test_is_admin_compares_the_adapter_too():
    admins = Admins(frozenset({_admin("1001")}))
    assert not admins.is_admin(ActorRef("other", "1001"))


def test_is_admin_matches_the_id_exactly_with_no_trimming_or_case_folding():
    admins = Admins(frozenset({_admin("1001")}))
    assert not admins.is_admin(_admin(""))
    assert not admins.is_admin(_admin("1001 "))
    assert not admins.is_admin(_admin("admin"))


def test_an_empty_policy_admits_nobody():
    assert not Admins(frozenset()).is_admin(_admin("1001"))


def test_iterating_yields_every_admin_once():
    actors = frozenset({_admin("1001"), _admin("1002")})
    admins = Admins(actors)
    assert set(admins) == actors
    assert len(list(admins)) == 2


def test_surface_ref_accepts_the_mirror_kind():
    # A Literal is not enforced at runtime, so the kind set is read from the annotation.
    assert "mirror" in typing.get_args(typing.get_type_hints(SurfaceRef)["kind"])
    ref = SurfaceRef("mirror", object_id=7)
    assert ref.kind == "mirror"
    assert ref.object_id == 7
    assert ref.scope_sub_id is None
