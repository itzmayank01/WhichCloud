"""The studio's own files reach the ZIP, and cannot escape it.

`/describe/export.tf` regenerates the project server-side, so every edit
and every file created in the Terraform studio was silently left out of
the download. The workspace is now laid over the generated files -- and
since its paths come from the browser, each is checked so an entry like
`../../.bashrc` cannot land outside the folder someone unzips into.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from whichcloud.api import DescribeExportIn, _apply_workspace, _workspace_path

GENERATED = {"main.tf": "generated", "outputs.tf": "o", "modules/vpc.tf": "vpc"}


def _body(**kw) -> DescribeExportIn:
    return DescribeExportIn(description="d", option="Cheapest", **kw)


def test_edits_created_files_and_deletions_all_reach_the_export():
    merged = _apply_workspace(GENERATED, _body(
        workspace={"main.tf": "edited", "network/sg.tf": "new", "modules/cache.tf": ""},
        removed=["outputs.tf"],
    ))
    assert merged == {
        "main.tf": "edited",
        "modules/vpc.tf": "vpc",
        "network/sg.tf": "new",
        "modules/cache.tf": "",
    }


def test_no_workspace_is_the_generated_project_unchanged():
    assert _apply_workspace(GENERATED, _body()) == GENERATED


@pytest.mark.parametrize("path", [
    "../evil.tf", "a/../../evil.tf", "/etc/passwd", "a//b.tf", "./a.tf",
    "a\\b.tf", "", "x\n.tf", "a" * 201,
])
def test_a_path_that_could_escape_the_archive_is_refused(path):
    with pytest.raises(HTTPException) as exc:
        _workspace_path(path)
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException):
        _apply_workspace(GENERATED, _body(workspace={path: "x"}))


def test_a_removed_path_is_checked_too():
    with pytest.raises(HTTPException):
        _apply_workspace(GENERATED, _body(removed=["../main.tf"]))


def test_size_and_count_are_bounded():
    with pytest.raises(HTTPException):
        _apply_workspace(GENERATED, _body(workspace={f"f{i}.tf": "" for i in range(201)}))
    with pytest.raises(HTTPException):
        _apply_workspace(GENERATED, _body(workspace={"big.tf": "x" * 2_000_001}))
