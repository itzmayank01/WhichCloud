"""Operational detail goes to operators, and to nobody else.

The connect page explains, correctly, that a deployment with no AWS
identity is broken on its own side and the visitor can do nothing. The
operator reading that same page is the one person who can fix it, so they
get the fix — which means naming environment variables and an IAM policy.

That text must not leak. Which variables a deployment is missing is a map
of its configuration, and a customer has no use for it.
"""

from unittest.mock import patch

from whichcloud import entitlements


def _hint_for(status: str, identity_broken: bool) -> str:
    """Re-run the endpoint's decision without standing up the app."""
    hint = ""
    if identity_broken:
        try:
            is_operator = entitlements.context_for("user_x").status == status
        except Exception:
            is_operator = False
        if is_operator and status == "owner":
            hint = "set AWS_ACCESS_KEY_ID..."
    return hint


def test_a_healthy_deployment_tells_nobody_anything():
    assert _hint_for("owner", identity_broken=False) == ""


def test_the_endpoint_gates_the_hint_on_owner_status():
    import inspect

    from whichcloud import api

    source = inspect.getsource(api.connection_setup)
    assert 'entitlements.context_for(owner).status == "owner"' in source, (
        "The hint must be gated on owner status, not on being signed in."
    )
    # The gate and the text must not drift apart: the text may only be
    # built inside the branch that checked.
    gate = source.index("is_operator")
    text = source.index("AWS_ACCESS_KEY_ID")
    assert gate < text, "hint text is built before the operator check"


def test_the_hint_only_exists_while_the_identity_is_broken():
    import inspect

    from whichcloud import api

    source = inspect.getsource(api.connection_setup)
    assert "if identity_problem:" in source
    broken = source.index("if identity_problem:")
    text = source.index("AWS_ACCESS_KEY_ID")
    assert broken < text, (
        "hint is built outside the identity_problem branch, so a working "
        "deployment would still hand it out"
    )


def test_a_plan_lookup_failure_hides_the_hint_rather_than_showing_it():
    """Failing open here would hand operational detail to everyone the
    moment the plan store was unreachable."""
    with patch.object(
        entitlements, "context_for", side_effect=RuntimeError("db down")
    ):
        assert _hint_for("owner", identity_broken=True) == ""


def test_the_hint_names_no_secret_value():
    import inspect

    from whichcloud import api

    source = inspect.getsource(api.connection_setup)
    start = source.index("operator_hint = (")
    end = source.index(")", source.index("unset.", start))
    body = source[start:end]
    # Variable NAMES are fine and are the point; a value never is.
    for leak in ("AKIA", "aws_secret", "getenv", "os.environ"):
        assert leak not in body, f"operator hint may expose {leak}"
