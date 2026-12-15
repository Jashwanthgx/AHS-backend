import os
import unittest

os.environ.setdefault(
    "JWT_SECRET_KEY",
    "test-only-secret-key-with-at-least-32-characters",
)

from app.main import app


class RouteAuthInventoryTests(unittest.TestCase):
    public_allowlist = {
        ("GET", "/jobs"),
        ("GET", "/jobs/{job_id}"),
        ("POST", "/api/v1/apply"),
        ("POST", "/auth/login"),
        ("GET", "/openapi.json"),
        ("GET", "/docs"),
        ("GET", "/docs/oauth2-redirect"),
        ("GET", "/redoc"),
    }

    def dependency_names(self, route):
        names = []

        def collect(dependencies):
            for dependency in dependencies:
                if dependency.call is not None:
                    names.append(getattr(dependency.call, "__name__", ""))
                collect(dependency.dependencies)

        collect(route.dependant.dependencies)
        return names

    def test_all_non_public_routes_require_get_current_user(self):
        violations = []

        for route in app.routes:
            for method in getattr(route, "methods", set()):
                if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                    continue
                path = getattr(route, "path", "")
                key = (method, path)
                if key in self.public_allowlist:
                    continue
                if "get_current_user" not in self.dependency_names(route):
                    violations.append(f"{method} {path}")

        self.assertEqual(
            violations,
            [],
            f"Routes missing get_current_user dependency: {violations}",
        )
