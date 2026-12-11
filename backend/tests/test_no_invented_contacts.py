"""No invented contact address may reach a user.

Three times now a plausible-looking address has been written into the
product: `sales@whichcloud.com` as the Enterprise tier's only call to
action, `support@whichcloud.com` in the FAQ, `support@whichcloud.io` in the
support panel, and `sales@whichcloud.com` again on the checkout page a
later change added. None of them are ours. `whichcloud.com` answers mail on
livemail.co.uk and Outlook; `whichcloud.io` answers on mailbox.org. Every
enquiry sent to one went to a stranger, and the sender saw a normal-looking
mailto link and no bounce.

The address belongs in settings (`site.contact_email`, set from
/account/payments), never in source. These tests fail the next copy of the
bug rather than waiting for someone to notice the silence.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FRONTEND = REPO / "frontend"

#: Scanned trees. Each is source that renders to a user.
TREES = ("app", "components", "lib")

#: An address in code, not in prose. A comment explaining the bug is fine
#: and several of them name the bad addresses on purpose, so a line that is
#: a comment is skipped before this is applied.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

COMMENT_STARTS = ("//", "*", "/*", "#")

#: Domains reserved for documentation (RFC 2606/6761) and the identifiers
#: that merely look like addresses. An example address cannot swallow mail
#: because nobody can own it -- which is the whole point of using one.
ALLOWED_SUFFIXES = (
    "example.com",
    "example.net",
    "example.org",
    ".example",
    ".invalid",
    ".test",
    ".localhost",
    # GCP service accounts are identities, not mailboxes.
    ".gserviceaccount.com",
)


def _allowed(address: str) -> bool:
    return address.lower().endswith(ALLOWED_SUFFIXES)


def _code_lines(text: str):
    """Lines with comments and docstrings dropped.

    Crude on purpose: where it is unsure it yields the line, so being wrong
    costs a test that asks a human to look rather than one that stays quiet.
    """
    in_c_block = False
    in_py_doc = ""
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if in_py_doc:
            if in_py_doc in line:
                in_py_doc = ""
            continue
        if in_c_block:
            if "*/" in line:
                in_c_block = False
            continue
        for quote in ('"""', "\'\'\'"):
            if line.startswith(quote) and line.count(quote) == 1:
                in_py_doc = quote
                break
        if in_py_doc:
            continue
        if line.startswith(('"""', "\'\'\'")):
            continue  # a one-line docstring
        if line.startswith("/*"):
            in_c_block = "*/" not in line
            continue
        if line.startswith(COMMENT_STARTS):
            continue
        yield n, raw


def _frontend_files():
    if not FRONTEND.is_dir():
        pytest.skip("frontend tree is not present in this checkout")
    for tree in TREES:
        root = FRONTEND / tree
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.suffix in {".ts", ".tsx"} and "node_modules" not in path.parts:
                yield path


def test_no_mailto_carries_a_literal_address():
    """Every mailto must be built from the configured address."""
    bad = []
    for path in _frontend_files():
        for n, line in _code_lines(path.read_text(encoding="utf-8")):
            for hit in re.finditer(r"mailto:([^\"'`}\s]*)", line):
                target = hit.group(1)
                if target.startswith("$") or target == "" or _allowed(target):
                    continue  # mailto:${contactEmail}
                bad.append(f"{path.relative_to(REPO)}:{n}: mailto:{target}")
    assert not bad, "a mailto with a hard-coded address:\n" + "\n".join(bad)


def test_no_address_shaped_literal_in_user_facing_source():
    """And none anywhere else in the rendered source either."""
    bad = []
    for path in _frontend_files():
        for n, line in _code_lines(path.read_text(encoding="utf-8")):
            for hit in EMAIL.finditer(line):
                if _allowed(hit.group(0)):
                    continue
                bad.append(f"{path.relative_to(REPO)}:{n}: {hit.group(0)}")
    assert not bad, (
        "an address in code rather than in settings:\n" + "\n".join(bad)
    )


def test_the_backend_does_not_name_a_mailbox_either():
    """Refusals a buyer reads are user-facing too."""
    pkg = REPO / "backend" / "whichcloud"
    bad = []
    for path in pkg.rglob("*.py"):
        for n, line in _code_lines(path.read_text(encoding="utf-8")):
            for hit in EMAIL.finditer(line):
                if _allowed(hit.group(0)):
                    continue
                bad.append(f"{path.relative_to(REPO)}:{n}: {hit.group(0)}")
    assert not bad, (
        "an address in code rather than in settings:\n" + "\n".join(bad)
    )
