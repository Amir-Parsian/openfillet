"""The checks before a benchmark calls a model, shared by the built-in tasks and CADGenBench: which
profiles, may their services be used, do they have a key, is the spending limit a number."""

from __future__ import annotations

import os
import sys
from typing import Any, List, Tuple, Union

from .runner import ProfileRef


def _refuse(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def chosen_profiles(args: Any) -> Union[int, List[Tuple[ProfileRef, Any]]]:
    """(reference, settings profile) for each ``--profile``, or for the active one. An exit status
    when one is unknown. ``NAME=MODEL`` profiles carry that model."""
    from dataclasses import replace

    from ..cli import _settings

    settings = _settings(args)
    refs = [ProfileRef.parse(p) for p in args.profile or ()]
    if not refs:
        active = settings.active()
        if active is None:
            return _refuse("No model profile is configured; see 'openfillet profiles'.")
        refs = [ProfileRef(label=active.name, ref=active.name)]
    out = []
    for ref in refs:
        profile = settings.get_profile(ref.ref)
        if profile is None:
            return _refuse("unknown profile %r; see 'openfillet profiles'" % ref.ref)
        out.append((ref, replace(profile, model=ref.model) if ref.model else profile))
    return out


def check_options(args: Any, refs: List[ProfileRef]) -> Union[int, None]:
    """An exit status when the options cannot be used, before anything is started."""
    if args.budget is not None and not 0 < args.budget < float("inf"):
        return _refuse("--budget must be more than 0.")
    if len({p.slug for p in refs}) < len(refs):
        return _refuse("Two profiles would share a results folder; give them different names.")
    if args.replay and not os.path.isdir(args.replay):
        return _refuse("No cassette folder at %s" % args.replay)
    return None


def prepare(args: Any, mode: str) -> Union[int, List[ProfileRef]]:
    """The profiles to benchmark, ready to run in ``mode``, or an exit status with the reason printed."""
    if mode not in ("live", "record"):
        refs = [ProfileRef.parse(p) for p in args.profile or ()]
        bad = check_options(args, refs)
        return refs if bad is None else bad
    chosen = chosen_profiles(args)
    if isinstance(chosen, int):
        return chosen
    refs = [ref for ref, _ in chosen]
    bad = check_options(args, refs)
    if bad is not None:
        return bad
    from ..cli_consent import require, worker_environment

    for _, profile in chosen:
        refused = require([profile], args.allow_remote)
        if refused is not None:
            return refused
        worker_environment(os.environ)  # isolated runs inherit --allow-remote
        if profile.needs_key and not profile.has_key:
            return _refuse("The profile %r has no API key%s." % (
                profile.name, " (set %s)" % profile.api_key_env if profile.api_key_env else ""))
    return refs
