"""Tests for cloud_logics.provisioning.fingerprint."""

from __future__ import annotations

from cloud_logics.provisioning.fingerprint import compute_identity_hash


def test_same_fingerprint_hashes_identically() -> None:
    fingerprint = {"machine_id": "abc", "cpu_serial": "123", "mac_address": "aa:bb", "hostname": "pi"}

    assert compute_identity_hash(fingerprint) == compute_identity_hash(dict(fingerprint))


def test_key_order_does_not_affect_the_hash() -> None:
    a = {"machine_id": "abc", "cpu_serial": "123"}
    b = {"cpu_serial": "123", "machine_id": "abc"}

    assert compute_identity_hash(a) == compute_identity_hash(b)


def test_different_fingerprints_hash_differently() -> None:
    a = {"machine_id": "abc"}
    b = {"machine_id": "xyz"}

    assert compute_identity_hash(a) != compute_identity_hash(b)


def test_hash_is_a_sha256_hex_digest() -> None:
    result = compute_identity_hash({"machine_id": "abc"})

    assert len(result) == 64
    assert all(c in "0123456789abcdef" for c in result)
