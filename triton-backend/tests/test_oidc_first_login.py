"""Regression tests for two simultaneous /api/auth/me requests."""

import unittest
from unittest.mock import DEFAULT, patch

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, create_engine

from app.core.identity import claims_from_user, resolve_user
from app.db.entities import UserEntity
from app.repositories import users


class OidcFirstLoginTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        UserEntity.__table__.create(engine)
        self.session = self.enterContext(Session(engine))
        self.claims = {"auth_provider": "oidc", "sub": "first", "email": "new@example.test"}
        self.first = users.create(
            self.session, email=self.claims["email"], name="First", auth_provider="oidc",
            oidc_subject="first", is_active=False,
        )

    def resolve_after_stale_lookup(self, subject):
        # Both initial reads missed the other request's insert. The unique index
        # and the read after rollback use the committed row in the real database.
        with (
            patch.object(users, "find_by_oidc_subject", return_value=None),
            patch.object(users, "find_by_email", wraps=users.find_by_email, side_effect=[None, DEFAULT]),
            patch("app.core.identity.should_bootstrap_oidc_admin", return_value=False),
        ):
            return resolve_user(self.session, {**self.claims, "sub": subject}, auto_create_oidc=True)

    def test_same_identity_reuses_pending_account(self):
        user = self.resolve_after_stale_lookup("first")
        self.assertEqual(user.id, self.first.id)
        self.assertFalse(claims_from_user(user, self.claims)["access_allowed"])
        self.assertEqual(users.count(self.session), 1)

    def test_different_subject_cannot_inherit_the_account(self):
        with self.assertRaises(IntegrityError):
            self.resolve_after_stale_lookup("different")
        self.assertEqual(self.first.oidc_subject, "first")
