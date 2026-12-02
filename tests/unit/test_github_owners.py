"""Render the agent's git configuration and gh wrapper, and run them.

Repositories of the owners in devbox_secrets[].github_owners must get the
placeholder of their own secret, every other repository the github_pat one,
from git (credential helper) and from gh (wrapper ahead of it in PATH).
"""
import os
import shutil
import stat
import subprocess

import jinja2
import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
TEMPLATES = os.path.join(ROOT, "roles", "agent_env", "templates")

DEFAULT = "github_pat_ironproxy_placeholder_0000"
ORG = "github_pat_org_placeholder_0000"
OWNERS = [{"owner": "My-Org", "name": "github_org_pat", "proxy_value": ORG}]

pytestmark = pytest.mark.skipif(not (shutil.which("git") and shutil.which("bash")), reason="needs git and bash")


def render(name, owners=OWNERS):
    env = jinja2.Environment(trim_blocks=True, undefined=jinja2.StrictUndefined,
                             loader=jinja2.FileSystemLoader(TEMPLATES))
    return env.get_template(name).render(
        __agent_env_github_owners=owners,
        __devbox_fake_github_token=DEFAULT,
        devbox_git_ssh_aliases=["project-alias"],
    )


def git_env(home):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(home), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GH_TOKEN=DEFAULT)
    return env


@pytest.fixture
def home(tmp_path):
    (tmp_path / "agent-gitconfig").write_text(render("agent-gitconfig.j2"))
    (tmp_path / ".gitconfig").write_text(f"[include]\n\tpath = {tmp_path / 'agent-gitconfig'}\n")
    return tmp_path


def git_password(home, url):
    out = subprocess.run(["git", "credential", "fill"], input=f"url={url}\n\n", env=git_env(home),
                         capture_output=True, text=True, check=True).stdout
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    assert fields["username"] == "x-access-token"
    return fields["password"]


@pytest.mark.parametrize("url, expected", [
    ("https://github.com/My-Org/app.git", ORG),
    ("https://github.com/my-org/app", ORG),          # also listed in lower case
    ("https://github.com/my-org-two/app.git", DEFAULT),  # path segments, not string prefixes
    ("https://github.com/someone/app.git", DEFAULT),
])
def test_git_credential_per_owner(home, url, expected):
    assert git_password(home, url) == expected


def test_gitconfig_without_owners_is_unchanged():
    text = render("agent-gitconfig.j2", owners=[])
    assert text.count("[credential") == 1 and "insteadOf = git@project-alias:" in text


@pytest.fixture
def gh(tmp_path):
    """The wrapper in bin/, a fake gh printing its tokens next in PATH."""
    for d in ("bin", "real", "work"):
        (tmp_path / d).mkdir()
    wrapper = tmp_path / "bin" / "gh"
    wrapper.write_text(render("gh-wrapper.j2"))
    real = tmp_path / "real" / "gh"
    real.write_text('#!/bin/sh\necho "${GH_TOKEN-unset} ${GITHUB_TOKEN-unset}"\n')
    for f in (wrapper, real):
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    env = git_env(tmp_path)
    env["PATH"] = f"{tmp_path / 'bin'}:{tmp_path / 'real'}:{os.environ['PATH']}"
    env.pop("GH_REPO", None)
    env.pop("GITHUB_TOKEN", None)

    def run(*args, cwd=tmp_path / "work", **extra):
        e = {**env, **extra}
        e = {k: v for k, v in e.items() if v is not None}
        out = subprocess.run([str(wrapper), *args], cwd=cwd, env=e, capture_output=True, text=True, check=True)
        gh_token, github_token = out.stdout.split()
        return gh_token, github_token

    run.tmp = tmp_path
    run.env = env
    return run


def repo(path, env, **remotes):
    path.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=path, env=env, check=True)
    for name, url in remotes.items():
        subprocess.run(["git", "remote", "add", name, url], cwd=path, env=env, check=True)
    return path


@pytest.mark.parametrize("args", [
    ["pr", "list", "-R", "my-org/app"],
    ["pr", "list", "--repo=github.com/My-Org/app"],
    ["pr", "list", "-RMY-ORG/app"],
    ["pr", "view", "https://github.com/my-org/app/pull/1"],
    ["api", "repos/my-org/app/pulls", "--paginate"],
    ["api", "-X", "GET", "/orgs/My-Org/repos"],
    ["repo", "view", "my-org/app"],
    ["repo", "clone", "my-org/app", "--", "--depth", "1"],
])
def test_gh_owner_from_arguments(gh, args):
    assert gh(*args) == (ORG, ORG)


@pytest.mark.parametrize("args", [
    ["pr", "list", "-R", "someone/app"],
    ["pr", "list", "-R", "my-org-two/app"],
    ["api", "repos/someone/app"],
    ["repo", "create", "someone/new", "--private"],
    ["issue", "create", "--body", "see my-org/app"],
    ["auth", "status"],
])
def test_gh_other_owners_keep_the_default(gh, args):
    assert gh(*args) == (DEFAULT, "unset")


def test_gh_owner_from_environment_and_remotes(gh):
    assert gh("issue", "list", GH_REPO="my-org/app") == (ORG, ORG)
    org = repo(gh.tmp / "org", gh.env, origin="https://github.com/my-org/app.git")
    assert gh("pr", "list", cwd=org) == (ORG, ORG)
    assert gh("api", "repos/{owner}/{repo}/pulls", cwd=org) == (ORG, ORG)
    assert gh("pr", "list", "-R", "someone/app", cwd=org) == (DEFAULT, "unset")   # -R wins
    ssh = repo(gh.tmp / "ssh", gh.env, origin="git@github.com:My-Org/app.git")
    assert gh("pr", "list", cwd=ssh) == (ORG, ORG)
    fork = repo(gh.tmp / "fork", gh.env, origin="https://github.com/someone/app",
                upstream="https://github.com/my-org/app")
    assert gh("pr", "list", cwd=fork) == (ORG, ORG)                               # upstream first
    subprocess.run(["git", "config", "remote.origin.gh-resolved", "base"], cwd=fork, env=gh.env, check=True)
    assert gh("pr", "list", cwd=fork) == (DEFAULT, "unset")                       # gh repo set-default
    mine = repo(gh.tmp / "mine", gh.env, origin="https://github.com/someone/app")
    assert gh("pr", "list", cwd=mine) == (DEFAULT, "unset")


def test_gh_explicit_token_is_kept(gh):
    assert gh("pr", "list", "-R", "my-org/app", GH_TOKEN="github_pat_chosen_by_hand") == \
        ("github_pat_chosen_by_hand", "unset")
    assert gh("pr", "list", "-R", "my-org/app", GH_TOKEN=None) == (ORG, ORG)
    assert gh("pr", "list", "-R", "someone/app", GH_TOKEN=None) == ("unset", "unset")


def test_gh_missing(gh):
    tools = gh.tmp / "tools"
    tools.mkdir()
    for t in ("git", "readlink", "head"):
        (tools / t).symlink_to(shutil.which(t))
    out = subprocess.run([str(gh.tmp / "bin" / "gh"), "--version"], env={**gh.env, "PATH": f"{gh.tmp / 'bin'}:{tools}"},
                         capture_output=True, text=True)
    assert out.returncode == 127 and "not installed" in out.stderr


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="needs shellcheck")
def test_gh_wrapper_shellcheck(tmp_path):
    script = tmp_path / "gh"
    script.write_text(render("gh-wrapper.j2"))
    out = subprocess.run(["shellcheck", str(script)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout
