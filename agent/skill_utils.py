"""Lightweight skill metadata utilities shared by prompt_builder and skills_tool.

This module intentionally avoids importing the tool registry, CLI config, or any
heavy dependency chain.  It is safe to import at module level without triggering
tool registration or provider resolution.
"""

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from hermes_constants import get_config_path, get_skills_dir, is_termux

logger = logging.getLogger(__name__)

# ── Platform mapping ──────────────────────────────────────────────────────

PLATFORM_MAP = {
    "macos": "darwin",
    "linux": "linux",
    "windows": "win32",
}

EXCLUDED_SKILL_DIRS = frozenset(
    (
        ".git",
        ".github",
        ".hub",
        ".archive",
        ".venv",
        "venv",
        "node_modules",
        "site-packages",
        "__pycache__",
        ".tox",
        ".nox",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".curator_backups",
        ".restore-backups",
    )
)

# Supporting files live inside a skill package and are loaded explicitly via
# skill_view(skill, file_path=...). They are not standalone skills and must not
# be scanned for active SKILL.md/DESCRIPTION.md entries, even if a Curator or
# archive workflow preserves a complete old skill package under references/.
SKILL_SUPPORT_DIRS = frozenset(("references", "templates", "assets", "scripts"))

# ── Org-shared skills (sync contract) ───────────────────────────
ORG_MIRROR_DIR_NAME = "_org"

# Maximum directory nesting depth walked during skill discovery.
#
# A valid skill lives at ``skills/<category>/<name>/SKILL.md`` which is depth 3
# relative to skills_dir (parts == ("category", "name")). Capped at 10 to keep a
# generous margin for nested categories (``social-media/twitter`` etc.) while
# bounding the worst case: a linear chain of plain directories (no symlinks, so
# neither the inode cycle check nor the realpath containment guard trips) would
# otherwise force unbounded traversal — a cheap local DoS via a deeply nested
# skill tree. (GAP-DEPTH t_5ea62b49)
MAX_SKILL_DEPTH = 10
ORG_ACTIVE_MARKER = ".active_org"


def read_active_org_id(skills_dir: Path) -> Optional[str]:
    """The org id whose mirror may resolve, or None (no org skills load)."""
    try:
        marker = skills_dir / ORG_MIRROR_DIR_NAME / ORG_ACTIVE_MARKER
        if not marker.exists():
            return None
        val = marker.read_text(encoding="utf-8").strip()
        return val or None
    except OSError:
        return None


def is_excluded_skill_path(path, *, root: Optional[Path] = None) -> bool:
    """True if *path* should be skipped by active skill scanners.

    Use this on every ``SKILL.md`` path produced by direct ``rglob`` scans to
    prune dependency, virtualenv, VCS, cache, and progressive-disclosure
    support-package paths. Centralising the check here keeps every
    skill-scanning site in sync with the shared exclusion set.

    Accepts a Path or string.
    """
    try:
        parts = path.parts  # Path
    except AttributeError:
        from pathlib import PurePath
        parts = PurePath(str(path)).parts
    return any(part.lower() in EXCLUDED_SKILL_DIRS for part in parts) or is_skill_support_path(
        path, root=root
    )


def walk_skill_files(root: Path, *, include_bak: bool = False):
    """Yield files under *root*, skipping excluded dirs and (by default) .bak files.

    A single shared iterator for every non-SKILL.md scan site so exclusion and
    backup-filtering behaviour stays consistent across tools. Excluded dirs are
    pruned via :func:`is_excluded_skill_path`; ``.bak``-suffixed files are
    skipped unless *include_bak* is True.
    """
    for fpath in sorted(root.rglob("*")):
        if not fpath.is_file():
            continue
        if is_excluded_skill_path(fpath):
            continue
        if not include_bak and fpath.suffix.lower() == ".bak":
            continue
        yield fpath


def is_skill_support_path(path, *, root: Optional[Path] = None) -> bool:
    """True if *path* is under a support dir of an actual skill root.

    ``references/``, ``templates/``, ``assets/``, and ``scripts/`` are
    progressive-disclosure support areas when they sit directly inside a skill
    directory containing ``SKILL.md``. They are not active discovery roots for
    standalone skills. A preserved package such as
    ``some-skill/references/old-skill-package/SKILL.md`` is documentation data
    unless the caller explicitly loads it via ``file_path``.

    Legitimate categories or skill names such as ``skills/scripts/foo`` remain
    discoverable because their ``scripts`` component is not directly under a
    directory that contains ``SKILL.md``.

    Callers MUST pass either an absolute path or the ``root=`` argument when the
    path is relative to a discovery root. When *path* is relative AND *root* is
    None, filesystem verification is impossible, so the function conservatively
    assumes the path IS a support path if it matches the pattern (support dir
    name appears at any position other than the first). This prevents silent
    false-negatives when callers pass relative tree-entry paths from remote
    listings (e.g. scanning a GitHub API tree where the path is never resolvable
    on the local filesystem). See GAP-B (t_87302583): the latent edge case at
    tools/skills_hub.py:3591 passed ``PurePosixPath(rel_dir + suffix)`` without
    ``root=`` and would have mis-classified a ``references/`` sub-skill as
    included.
    """
    path_obj = path if isinstance(path, Path) else Path(str(path))
    parts = path_obj.parts
    # Last component may be a file or candidate skill directory name. Only
    # components before the leaf can be containing support directories.
    for idx, part in enumerate(parts[:-1]):
        if part.lower() not in SKILL_SUPPORT_DIRS or idx == 0:
            continue
        skill_root = Path(*parts[:idx])
        if root is not None and not path_obj.is_absolute():
            skill_root = root / skill_root
        if (skill_root / "SKILL.md").exists():
            return True
        # Relative path with no root: cannot stat the local filesystem to
        # confirm whether a SKILL.md sits above this support dir. Apply a
        # HEURISTIC fallback that fires only when BOTH:
        #   (a) the component directly before the support dir is shaped like
        #       a real skill root (kebab-case or snake_case — contains at
        #       least one separator). Broad CATEGORY names used in remote
        #       skill trees ('devops', 'coding', 'mlops', 'creative') are
        #       single plain words and must NOT trip the heuristic — in
        #       'devops/references/old/my-tool/SKILL.md' the 'references'
        #       component is a subcategory, not support data under a skill.
        #   (b) the structure still suggests deep nesting typical of archived
        #       packages (2+ components between the support dir and the leaf).
        # Guard (a) fixes DIVERGENCE #4 / t_5b597a90 (PROD BUG): without it
        # the old heuristic silently dropped valid skills in categories named
        # 'scripts', 'templates', 'assets', or 'references' during remote-tree
        # scans. See GAP-B (t_87302583) for the original conservative
        # rationale and t_3db51875 for the too-aggressive fallback history.
        if root is None and not path_obj.is_absolute():
            parent = parts[idx - 1]
            # GAP-DEEP2-A / t_e1d5afa7: the parent must LOOK LIKE a skill root
            # AND NOT look like an umbrella CATEGORY. Compound-named categories
            # (imagegen-control-suite, ml-pipeline, voice-app-server, ...) would
            # otherwise trip the heuristic and drop real skills in remote-tree
            # scans. A genuine skill root (my-skill, error-prevention-checklist)
            # passes both checks and is still excluded correctly.
            if _looks_like_skill_root_name(parent) and not _looks_like_category_name(
                parent
            ):
                components_after_support = len(parts) - idx - 2  # exclude leaf
                if components_after_support >= 0:
                    return True
    return False


# A genuine skill root (the directory that directly contains a support dir
# such as references/ / templates/ / assets/ / scripts/) follows Hermes skill
# naming conventions: compound kebab-case or snake_case (e.g. 'my-tool',
# 'error-prevention-checklist', 'subagent_preflight'). Broad CATEGORY names
# used in remote skill trees ('devops', 'coding', 'mlops', 'creative') are
# single plain words. The heuristic for relative paths without root= uses
# this distinction to avoid false-positive exclusion of skills that live in
# categories named 'scripts', 'templates', etc. (DIVERGENCE #4 / t_5b597a90).
_SKILL_ROOT_NAME_RE = re.compile(r"^[a-z0-9]+[-_][a-z0-9]+(?:[-_][a-z0-9]+)*$")


def _looks_like_skill_root_name(name: str) -> bool:
    """True if *name* is shaped like a skill-root directory (compound kebab/snake).

    Single plain words ('devops', 'coding') return False — those are typical
    category names in remote skill trees, not skill roots. This guard is used
    by the no-root heuristic in :func:`is_skill_support_path` to avoid
    treating a category-named-like-support-dir as an actual support path.
    """
    if not name or "/" in name or "\\" in name:
        return False
    return bool(_SKILL_ROOT_NAME_RE.match(name.lower()))


# GAP-DEEP2-A / t_e1d5afa7: the compound-name heuristic above over-fires on
# UMBRELLA CATEGORY folders that happen to use kebab/snake naming. In practice
# many top-level skill categories are compound-named collections that contain
# MULTIPLE skills (not a single skill root), so their support subdirs are
# categorisation, not archived-package data:
#   imagegen-control-suite/references/...   swarmui-training-data-research/scripts/...
#   voice-app-server/scripts/...           video-image-generation-research/scripts/...
#   chat-log-hive-mind/scripts/...         baoyu-comic/references/...
#   swimsuit-vision-2026-08-25/scripts/... ml-pipeline/...  dev-tools/...  web-apps/...
# Treating these as skill roots silently drops real skills during remote-tree
# scans. A category name shares these signals (vs a genuine skill root):
#   * it is a known umbrella identifier (curated denylist, grows over time), OR
#   * it ends in a domain/suite discriminator: -suite, -research, -server,
#     -vision, -data, -control, -stack, -ops, -ecosystem, -pipeline, -tools,
#     -apps, -2025 / -2026 (dated snapshot), or follows <topic>-<date> shape.
# Single-word categories ('devops', 'coding') are still caught by
# _looks_like_skill_root_name returning False. This guard is denylist-first
# (never drops a known good) with a conservative suffix net for the common
# suffix families; new umbrella categories are added to the denylist as found.
_KNOWN_CATEGORY_NAMES = frozenset(
    (
        "imagegen-control-suite",
        "swarmui-training-data-research",
        "voice-app-server",
        "video-image-generation-research",
        "chat-log-hive-mind",
        "baoyu-comic",
        "swimsuit-vision-2026-08-25",
        "ml-pipeline",
        "dev-tools",
        "web-apps",
        "imagegen-ecosystem",
        "imagegen-ecosystem-exhaustive",
        "imagegen-master-control",
    )
)
# Conservative suffix families that mark an UMBRELLA CATEGORY rather than a
# single skill root. These never appear on real skill-root names in practice.
_CATEGORY_NAME_SUFFIX_RE = re.compile(
    r"(?:"
    r"-(?:suite|research|server|vision|control|stack|ops|ecosystem|pipeline|"
    r"tools|apps|data|hub|set|collection|bundle|pack|platform|framework)"
    r"|-\d{4}(?:-\d{2})*$)$"
)


def _looks_like_category_name(name: str) -> bool:
    """True if *name* is shaped like an UMBRELLA CATEGORY, not a skill root.

    Used by the no-root heuristic to cancel a false-positive skill-root match
    (GAP-DEEP2-A / t_e1d5afa7). A name is category-shaped when it is a known
    umbrella identifier OR ends in a domain/suite/date discriminator. Single
    plain words ('devops') return False here (handled upstream by
    _looks_like_skill_root_name).
    """
    if not name or "/" in name or "\\" in name:
        return False
    low = name.lower()
    if low in _KNOWN_CATEGORY_NAMES:
        return True
    return bool(_CATEGORY_NAME_SUFFIX_RE.search(low))


def _is_excluded_skill_dir(dirname: str, has_skill_md: bool, parent_path: Optional[str] = None) -> bool:
    """Dir-level exclusion predicate for os.walk skill scanners.

    Centralizes the conditions that prune a directory from skill
    discovery so both ``iter_skill_index_files`` (skill_utils) and
    ``_build_skills_manifest`` (prompt_builder) stay in lockstep.

    A directory is excluded when any of:
    * it is a well-known non-skill dir (``EXCLUDED_SKILL_DIRS``)
    * its name ends with ``.bak`` (curator/backup artefacts — mirrors the
      per-path check in :func:`is_excluded_skill_path`)
    * its name starts with ``.__`` (Python ``__dunder__``-style hidden
      scratch dirs that leak backup/temp skill manifests — mirrors the
      per-path check in :func:`is_excluded_skill_path`)
    * the parent already contains ``SKILL.md`` and this dir is a support
      subdirectory (``references/``, ``templates/``, ``assets/``,
      ``scripts/``) — those are progressive-disclosure data, not
      standalone skills
    * it is a symlink whose *resolved target* path contains any
      ``EXCLUDED_SKILL_DIRS`` component — prevents a benign-named symlink
      (e.g. ``skills/innocent-name -> skills/.venv``) from leaking
      excluded content into the skill index (t_cae1a22e)
    """
    if dirname.lower() in EXCLUDED_SKILL_DIRS:
        return True
    if dirname.lower().endswith(".bak"):
        return True
    if dirname.lower().startswith(".__"):
        return True
    if has_skill_md and dirname.lower() in SKILL_SUPPORT_DIRS:
        return True
    # Symlink target resolution: a symlink with a benign name that points
    # into an excluded directory must also be pruned. Without this check,
    # ``skills/innocent-name -> skills/.venv`` passes the name-check above
    # and its contents get indexed. See t_cae1a22e.
    if parent_path is not None:
        import os as _os
        from pathlib import Path as _Path
        full = _os.path.join(parent_path, dirname)
        try:
            if _os.path.islink(full):
                real = _os.path.realpath(full)
                real_parts = _Path(real).parts
                # Also check .__ prefix and .bak suffix
                # on resolved path components, not just EXCLUDED_SKILL_DIRS.
                if (any(p.lower() in EXCLUDED_SKILL_DIRS for p in real_parts)
                        or any(p.lower().startswith(".__") for p in real_parts)
                        or any(p.lower().endswith(".bak") for p in real_parts)):
                    return True
        except OSError:
            pass
    return False


# ── Lazy YAML loader ─────────────────────────────────────────────────────

_yaml_load_fn = None


def yaml_load(content: str):
    """Parse YAML with lazy import and CSafeLoader preference."""
    global _yaml_load_fn
    if _yaml_load_fn is None:
        import yaml

        loader = getattr(yaml, "CSafeLoader", None) or yaml.SafeLoader

        def _load(value: str):
            return yaml.load(value, Loader=loader)

        _yaml_load_fn = _load
    return _yaml_load_fn(content)


# ── Frontmatter parsing ──────────────────────────────────────────────────


def parse_frontmatter(content: str) -> Tuple[Dict[str, Any], str]:
    """Parse YAML frontmatter from a markdown string.

    Uses yaml with CSafeLoader for full YAML support (nested metadata, lists)
    with a fallback to simple key:value splitting for robustness.

    Returns:
        (frontmatter_dict, remaining_body)
    """
    frontmatter: Dict[str, Any] = {}
    body = content

    if not content.startswith("---"):
        return frontmatter, body

    end_match = re.search(r"\n---\s*\n", content[3:])
    if not end_match:
        return frontmatter, body

    yaml_content = content[3 : end_match.start() + 3]
    body = content[end_match.end() + 3 :]

    try:
        parsed = yaml_load(yaml_content)
        if isinstance(parsed, dict):
            frontmatter = parsed
    except Exception:
        # Fallback: simple key:value parsing for malformed YAML
        for line in yaml_content.strip().split("\n"):
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            frontmatter[key.strip()] = value.strip()

    return frontmatter, body


# ── Platform matching ─────────────────────────────────────────────────────


def skill_matches_platform_list(platforms: Any) -> bool:
    """Return True when *platforms* is compatible with the current OS."""
    if not platforms:
        return True
    if not isinstance(platforms, list):
        platforms = [platforms]
    current = sys.platform
    running_in_termux = is_termux()
    for platform in platforms:
        normalized = str(platform).lower().strip()
        mapped = PLATFORM_MAP.get(normalized, normalized)
        if current.startswith(mapped):
            return True
        # Termux runs a Linux userland on Android. Accept linux-tagged
        # skills regardless of whether sys.platform is "linux" (pre-3.13
        # Termux) or "android" (Python 3.13+ Termux, and any other
        # Android runtime).
        if running_in_termux and mapped == "linux":
            return True
        # Explicit termux/android tags match a Termux session too.
        if running_in_termux and mapped in ("termux", "android"):
            return True
    return False


def skill_matches_platform(frontmatter: Dict[str, Any]) -> bool:
    """Return True when the skill is compatible with the current OS.

    Skills declare platform requirements via a top-level ``platforms`` list
    in their YAML frontmatter::

        platforms: [macos]          # macOS only
        platforms: [macos, linux]   # macOS and Linux

    If the field is absent or empty the skill is compatible with **all**
    platforms (backward-compatible default).

    Termux note: on Termux/Android, ``sys.platform`` is ``"linux"`` on
    older Pythons but became ``"android"`` on Python 3.13+. Termux is a
    Linux userland riding on the Android kernel, so skills tagged
    ``linux`` are treated as compatible in Termux regardless of which
    ``sys.platform`` value Python reports. Individual Linux commands
    inside a skill may still misbehave (no systemd, BusyBox utils, no
    apt/dnf, etc.) but that is on the skill, not on platform gating.
    """
    return skill_matches_platform_list(frontmatter.get("platforms"))


# ── Environment matching ──────────────────────────────────────────────────

# Recognized environment tags and how each is detected. An environment tag is
# a *relevance* gate, not a hard-compatibility gate (that is what ``platforms:``
# is for). A skill tagged for an environment it isn't relevant to is hidden from
# the skills index / offer surfaces so it does not add noise for users who will
# never need it — but it can ALWAYS still be loaded explicitly (``skill_view``,
# ``--skills``), because an explicit request is explicit consent.
#
# Detection is cached for the process lifetime via ``_ENV_DETECT_CACHE``.
_KNOWN_ENVIRONMENTS = frozenset({"kanban", "docker", "s6"})

_ENV_DETECT_CACHE: Dict[str, bool] = {}


def _detect_environment(env: str) -> bool:
    """Return True when the named runtime environment is currently active.

    Cached per process. Unknown env names return True (fail-open: never hide a
    skill because of a tag we don't understand).
    """
    if env in _ENV_DETECT_CACHE:
        return _ENV_DETECT_CACHE[env]

    result = True
    if env == "kanban":
        # Kanban is "active" either as a dispatcher-spawned worker (the
        # dispatcher sets ``HERMES_KANBAN_TASK`` / ``HERMES_KANBAN_BOARD`` in the
        # worker env) or as an orchestrator profile that has opted into the
        # kanban toolset. Mirror the same signals the kanban tools themselves
        # gate on (``tools/kanban_tools.py``) so the offer filter agrees with
        # tool availability.
        if os.getenv("HERMES_KANBAN_TASK") or os.getenv("HERMES_KANBAN_BOARD"):
            result = True
        else:
            try:
                from tools.kanban_tools import _profile_has_kanban_toolset

                result = bool(_profile_has_kanban_toolset())
            except Exception:
                result = False
    elif env == "docker":
        try:
            from hermes_constants import is_container

            result = is_container()
        except Exception:
            result = False
    elif env == "s6":
        # The Hermes Docker image runs s6-overlay as PID 1 (/init). s6 plants
        # its runtime scaffolding under /run/s6 and ships its admin tree under
        # /package/admin/s6-overlay. Either marker means we're inside an
        # s6-supervised container.
        result = os.path.isdir("/run/s6") or os.path.isdir(
            "/package/admin/s6-overlay"
        )

    _ENV_DETECT_CACHE[env] = result
    return result


def skill_matches_environment(frontmatter: Dict[str, Any]) -> bool:
    """Return True when the skill is relevant to the current runtime environment.

    Skills may declare an ``environments`` list in their YAML frontmatter::

        environments: [kanban]        # only relevant when kanban is active
        environments: [s6]            # only relevant inside the s6 Docker image
        environments: [docker]        # only relevant inside any container

    If the field is absent or empty the skill is relevant in **all**
    environments (backward-compatible default).

    This is an OFFER-time filter: it controls whether a skill shows up in the
    skills index / autocomplete / slash-command list. It is intentionally NOT
    enforced by ``skill_view`` or ``--skills`` preloading — an explicit load is
    explicit consent, and load-bearing force-loads (e.g. a dispatcher pinning
    a task to a specialist skill via ``--skills``) must always succeed
    regardless of how the offer surfaces filter the skill.

    A skill matches when ANY of its declared environments is currently active
    (OR semantics, mirroring ``platforms``). Unknown env tags fail open.
    """
    environments = frontmatter.get("environments")
    if not environments:
        return True
    if not isinstance(environments, list):
        environments = [environments]
    for env in environments:
        normalized = str(env).lower().strip()
        if not normalized:
            continue
        if normalized not in _KNOWN_ENVIRONMENTS:
            # Tag we don't understand — don't hide the skill over it.
            return True
        if _detect_environment(normalized):
            return True
    return False


# ── Disabled skills ───────────────────────────────────────────────────────


_RAW_CONFIG_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}


def _raw_config_cache_clear() -> None:
    """Test hook — drop the shared raw config cache."""
    _RAW_CONFIG_CACHE.clear()


def _load_raw_config() -> Dict[str, Any]:
    """Read config.yaml with a shared mtime+size keyed cache.

    This module intentionally avoids importing ``hermes_cli.config`` on the
    skill prompt/build path. A tiny local cache gives the same repeated-read
    win without pulling the heavier CLI config stack into startup.
    """
    config_path = get_config_path()
    if not config_path.exists():
        return {}
    try:
        stat = config_path.stat()
        cache_key = (str(config_path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        cache_key = None

    if cache_key is not None:
        cached = _RAW_CONFIG_CACHE.get(cache_key)
        if cached is not None:
            return cached

    try:
        parsed = yaml_load(config_path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.debug("Could not read skill config %s: %s", config_path, e)
        return {}
    if not isinstance(parsed, dict):
        return {}

    if cache_key is not None:
        _RAW_CONFIG_CACHE.clear()
        _RAW_CONFIG_CACHE[cache_key] = parsed
    return parsed


def get_disabled_skill_names(platform: str | None = None) -> Set[str]:
    """Read disabled skill names from config.yaml.

    Args:
        platform: Explicit platform name (e.g. ``"telegram"``).  When
            *None*, resolves from ``HERMES_PLATFORM`` or
            ``HERMES_SESSION_PLATFORM`` env vars.  Returns the global
            disabled list, unioned with the platform-specific list when a
            platform is resolved (a globally-disabled skill stays disabled
            on every platform).

    Reads the config file directly (no CLI config imports) to stay
    lightweight.
    """
    parsed = _load_raw_config()
    if not parsed:
        return set()

    skills_cfg = parsed.get("skills")
    if not isinstance(skills_cfg, dict):
        return set()

    from gateway.session_context import get_session_env
    resolved_platform = (
        platform
        or os.getenv("HERMES_PLATFORM")
        or get_session_env("HERMES_SESSION_PLATFORM")
    )
    global_disabled = _normalize_string_set(skills_cfg.get("disabled"))
    if resolved_platform:
        platform_disabled = (skills_cfg.get("platform_disabled") or {}).get(
            resolved_platform
        )
        if platform_disabled is not None:
            return global_disabled | _normalize_string_set(platform_disabled)
    return global_disabled


def _normalize_string_set(values) -> Set[str]:
    if values is None:
        return set()
    if isinstance(values, str):
        values = [values]
    return {str(v).strip() for v in values if str(v).strip()}


# ── External skills directories ──────────────────────────────────────────

# (config_path_str, mtime_ns) -> resolved external dirs list.  Keyed by
# mtime_ns so a config.yaml edit mid-run is picked up automatically;
# otherwise every call would re-read + re-YAML-parse the 15KB config,
# which becomes the dominant cost of ``hermes`` startup when ~120 skills
# each trigger a category lookup during banner construction (10+ seconds
# of pure waste).
_EXTERNAL_DIRS_CACHE: Dict[Tuple[str, int], List[Path]] = {}


def _external_dirs_cache_clear() -> None:
    """Test hook — drop the in-process cache."""
    _EXTERNAL_DIRS_CACHE.clear()
    _raw_config_cache_clear()


def get_external_skills_dirs() -> List[Path]:
    """Read ``skills.external_dirs`` from config.yaml and return validated paths.

    Each entry is expanded (``~`` and ``${VAR}``) and resolved to an absolute
    path.  Only directories that actually exist are returned.  Duplicates and
    paths that resolve to the local ``~/.hermes/skills/`` are silently skipped.

    Cached in-process, keyed on ``config.yaml`` mtime — the function is
    called once per skill during banner / tool-registry scans, and YAML
    parsing a non-trivial config dominates ``hermes`` cold-start time
    when the cache is absent.
    """
    config_path = get_config_path()
    if not config_path.exists():
        return []

    # Cache key: (absolute path, mtime_ns).  stat() is ~2us vs ~85ms for
    # the full YAML parse, so the fast path is nearly free.
    try:
        stat = config_path.stat()
        cache_key: Tuple[str, int] = (str(config_path), stat.st_mtime_ns)
    except OSError:
        cache_key = None  # type: ignore[assignment]

    if cache_key is not None:
        cached = _EXTERNAL_DIRS_CACHE.get(cache_key)
        if cached is not None:
            # Return a copy so callers can't mutate the cached list.
            return list(cached)

    parsed = _load_raw_config()
    if not parsed:
        return []

    skills_cfg = parsed.get("skills")
    if not isinstance(skills_cfg, dict):
        return []

    raw_dirs = skills_cfg.get("external_dirs")
    if not raw_dirs:
        result: List[Path] = []
        if cache_key is not None:
            _EXTERNAL_DIRS_CACHE[cache_key] = list(result)
        return result
    if isinstance(raw_dirs, str):
        raw_dirs = [raw_dirs]
    if not isinstance(raw_dirs, list):
        return []

    from hermes_constants import get_hermes_home

    hermes_home = get_hermes_home()
    local_skills = get_skills_dir().resolve()
    seen: Set[Path] = set()
    result = []

    for entry in raw_dirs:
        entry = str(entry).strip()
        if not entry:
            continue
        # Expand ~ and environment variables
        expanded = os.path.expanduser(os.path.expandvars(entry))
        p = Path(expanded)
        # Resolve relative paths against HERMES_HOME, not cwd
        if not p.is_absolute():
            p = (hermes_home / p).resolve()
        else:
            p = p.resolve()
        if p == local_skills:
            continue
        if p in seen:
            continue
        if p.is_dir():
            seen.add(p)
            result.append(p)
        else:
            logger.debug("External skills dir does not exist, skipping: %s", p)

    if cache_key is not None:
        _EXTERNAL_DIRS_CACHE[cache_key] = list(result)
    return result


def get_all_skills_dirs() -> List[Path]:
    """Return all skill directories: local ``~/.hermes/skills/`` first, then external.

    The local dir is always first (and always included even if it doesn't exist
    yet — callers handle that).  External dirs follow in config order.
    """
    dirs = [get_skills_dir()]
    dirs.extend(get_external_skills_dirs())
    return dirs


def normalize_skill_lookup_name(identifier: str) -> str:
    """Normalize a skill identifier to a ``skill_view()``-safe relative path.

    Slash commands and cron jobs may store absolute paths to skills that live
    under ``~/.hermes/skills/`` (including via symlinks) or configured
    ``skills.external_dirs``. ``skill_view()`` rejects absolute names for
    security, so callers must translate trusted absolute paths to their
    relative form first.
    """
    raw_identifier = (identifier or "").strip()
    if not raw_identifier:
        return raw_identifier

    identifier_path = Path(raw_identifier).expanduser()
    if not identifier_path.is_absolute():
        return raw_identifier.lstrip("/")

    # Look the primary skills root up on tools.skills_tool at CALL time
    # (not via get_skills_dir()): callers and tests patch
    # ``tools.skills_tool.SKILLS_DIR`` and skill_view() itself resolves
    # against that module attribute, so normalization must agree with the
    # exact root skill_view() will enforce.  Import deferred to avoid a
    # module cycle (tools.skills_tool imports agent.skill_utils).
    try:
        from tools import skills_tool as _skills_tool
        primary_root = Path(_skills_tool.SKILLS_DIR)
    except Exception:
        primary_root = get_skills_dir()

    trusted_roots = [primary_root]
    try:
        trusted_roots.extend(get_external_skills_dirs())
    except Exception:
        pass

    # Prefer the lexical path under a trusted skill root before resolving
    # symlinks. Slash-command discovery can legitimately find a skill via
    # ~/.hermes/skills/<name> where <name> is a symlink to a checked-out
    # skill elsewhere. Resolving first turns that trusted visible path into
    # an arbitrary absolute path that skill_view() refuses to load.
    for root in trusted_roots:
        try:
            return str(identifier_path.relative_to(root))
        except ValueError:
            continue

    try:
        return str(identifier_path.resolve().relative_to(primary_root.resolve()))
    except Exception:
        logger.debug(
            "Skill identifier %r is an absolute path outside trusted skills "
            "roots — passing through unchanged (skill_view will reject it)",
            raw_identifier,
        )
        return raw_identifier


def _resolve_for_skill_ownership(path) -> Path:
    path_obj = path if isinstance(path, Path) else Path(str(path))
    try:
        return path_obj.expanduser().resolve()
    except (OSError, RuntimeError):
        return path_obj.expanduser().absolute()


def is_external_skill_path(path) -> bool:
    """Return True when ``path`` lives under a configured external skills dir.

    ``skills.external_dirs`` are externally owned: Hermes can discover and view
    their skills, and foreground user-directed tool calls may still edit them,
    but autonomous lifecycle maintenance must treat them as read-only. This
    helper centralizes the ownership boundary so curator/reporting/tool paths do
    not each need to re-interpret the config.
    """
    candidate = _resolve_for_skill_ownership(path)
    for root in get_external_skills_dirs():
        resolved_root = _resolve_for_skill_ownership(root)
        try:
            candidate.relative_to(resolved_root)
            return True
        except ValueError:
            continue
    return False


# ── Condition extraction ──────────────────────────────────────────────────


def extract_skill_conditions(frontmatter: Dict[str, Any]) -> Dict[str, List]:
    """Extract conditional activation fields from parsed frontmatter."""
    metadata = frontmatter.get("metadata")
    # Handle cases where metadata is not a dict (e.g., a string from malformed YAML)
    if not isinstance(metadata, dict):
        metadata = {}
    hermes = metadata.get("hermes") or {}
    if not isinstance(hermes, dict):
        hermes = {}
    return {
        "fallback_for_toolsets": hermes.get("fallback_for_toolsets", []),
        "requires_toolsets": hermes.get("requires_toolsets", []),
        "fallback_for_tools": hermes.get("fallback_for_tools", []),
        "requires_tools": hermes.get("requires_tools", []),
    }


# ── Skill config extraction ───────────────────────────────────────────────


def extract_skill_config_vars(frontmatter: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract config variable declarations from parsed frontmatter.

    Skills declare config.yaml settings they need via::

        metadata:
          hermes:
            config:
              - key: wiki.path
                description: Path to the LLM Wiki knowledge base directory
                default: "~/wiki"
                prompt: Wiki directory path

    Returns a list of dicts with keys: ``key``, ``description``, ``default``,
    ``prompt``.  Invalid or incomplete entries are silently skipped.
    """
    metadata = frontmatter.get("metadata")
    if not isinstance(metadata, dict):
        return []
    hermes = metadata.get("hermes")
    if not isinstance(hermes, dict):
        return []
    raw = hermes.get("config")
    if not raw:
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []

    result: List[Dict[str, Any]] = []
    seen: set = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "")).strip()
        if not key or key in seen:
            continue
        # Must have at least key and description
        desc = str(item.get("description", "")).strip()
        if not desc:
            continue
        entry: Dict[str, Any] = {
            "key": key,
            "description": desc,
        }
        default = item.get("default")
        if default is not None:
            entry["default"] = default
        prompt_text = item.get("prompt")
        if isinstance(prompt_text, str) and prompt_text.strip():
            entry["prompt"] = prompt_text.strip()
        else:
            entry["prompt"] = desc
        seen.add(key)
        result.append(entry)
    return result


def discover_all_skill_config_vars() -> List[Dict[str, Any]]:
    """Scan all enabled skills and collect their config variable declarations.

    Walks every skills directory, parses each SKILL.md frontmatter, and returns
    a deduplicated list of config var dicts.  Each dict also includes a
    ``skill`` key with the skill name for attribution.

    Disabled and platform-incompatible skills are excluded.
    """
    all_vars: List[Dict[str, Any]] = []
    seen_keys: set = set()

    disabled = get_disabled_skill_names()
    for skills_dir in get_all_skills_dirs():
        if not skills_dir.is_dir():
            continue
        for skill_file in iter_skill_index_files(skills_dir, "SKILL.md"):
            try:
                raw = skill_file.read_text(encoding="utf-8")
                frontmatter, _ = parse_frontmatter(raw)
            except Exception:
                continue

            skill_name = frontmatter.get("name") or skill_file.parent.name
            if str(skill_name) in disabled:
                continue
            if not skill_matches_platform(frontmatter):
                continue

            config_vars = extract_skill_config_vars(frontmatter)
            for var in config_vars:
                if var["key"] not in seen_keys:
                    var["skill"] = str(skill_name)
                    all_vars.append(var)
                    seen_keys.add(var["key"])

    return all_vars


# Storage prefix: all skill config vars are stored under skills.config.*
# in config.yaml.  Skill authors declare logical keys (e.g. "wiki.path");
# the system adds this prefix for storage and strips it for display.
SKILL_CONFIG_PREFIX = "skills.config"


def _resolve_dotpath(config: Dict[str, Any], dotted_key: str):
    """Walk a nested dict following a dotted key.  Returns None if any part is missing."""
    parts = dotted_key.split(".")
    current = config
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current


def resolve_skill_config_values(
    config_vars: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Resolve current values for skill config vars from config.yaml.

    Skill config is stored under ``skills.config.<key>`` in config.yaml.
    Returns a dict mapping **logical** keys (as declared by skills) to their
    current values (or the declared default if the key isn't set).
    Path values are expanded via ``os.path.expanduser``.
    """
    config = _load_raw_config()

    resolved: Dict[str, Any] = {}
    for var in config_vars:
        logical_key = var["key"]
        storage_key = f"{SKILL_CONFIG_PREFIX}.{logical_key}"
        value = _resolve_dotpath(config, storage_key)

        if value is None or (isinstance(value, str) and not value.strip()):
            value = var.get("default", "")

        # Expand ~ in path-like values
        if isinstance(value, str) and ("~" in value or "${" in value):
            value = os.path.expanduser(os.path.expandvars(value))

        resolved[logical_key] = value

    return resolved


# ── Description extraction ────────────────────────────────────────────────


def extract_skill_description(frontmatter: Dict[str, Any]) -> str:
    """Extract a truncated description from parsed frontmatter."""
    raw_desc = frontmatter.get("description", "")
    if not raw_desc:
        return ""
    desc = str(raw_desc).strip().strip("'\"")
    if len(desc) > 60:
        return desc[:57] + "..."
    return desc


# ── File iteration ────────────────────────────────────────────────────────


def walk_skills_safe(skills_dir: Path):
    """Safe os.walk generator over *skills_dir* with cycle and escape guards.

    Yields ``(root, dirs, files)`` tuples identical to ``os.walk(followlinks=True)``
    but with four safety layers applied **before** yielding:

    1. **Cycle detection** — dual mechanism:
       (a) Primary: ``seen_realpaths`` set tracks every visited directory by its
       resolved realpath. This catches symlink loops (A->B->A) and mutual cycles
       where A is first visited as a real directory, then re-entered via a symlink.
       (b) Secondary: ``seen_inodes`` set (guarded by ``os.path.islink``) provides
       belt-and-suspenders inode tracking for symlinks only. Bind mounts share
       inodes with their source but have different realpaths, so the realpath
       check above already handles them; the inode guard covers edge cases where
       realpath resolution might differ across mount namespaces.
       Together these prevent infinite walks while avoiding false-prunes on
       bind mounts and overlayfs (GAP-1: bind-mount false-prune, t_4ff3e086).
    2. **Containment guard** — resolves each directory via ``realpath`` and skips
       any that escape *skills_dir*, preventing symlinks pointing outside the
       tree from leaking unrelated files into the skill index.
    3. **TOCTOU handling** — ``os.stat`` calls for inode tracking are wrapped in
       try/except OSError to gracefully handle symlinks whose targets were removed
       between ``os.walk`` yielding *root* and the stat call (e.g. concurrent
       skill deletion or curator prune).
    4. **Org mirror pruning** — when inside ``_org/``, only the active org's
       subdirectory is descended into; stale mirrors are silently skipped.
    5. **Excluded-dir filtering** — delegates to :func:`_is_excluded_skill_dir`
       so VCS, venv, cache, and support directories are never yielded.
    6. **Depth cap** — directories deeper than ``MAX_SKILL_DEPTH`` (10 levels
       below *skills_dir*) are pruned via ``dirs.clear()``. A valid skill lives
       at ``skills/<category>/<name>/SKILL.md`` (depth 3); nested categories
       push this to 4. The cap bounds worst-case traversal from a linear chain
       of plain directories that bypass both the inode cycle check and the
       realpath containment guard (GAP-DEPTH, t_5ea62b49).

    Callers iterate this generator instead of raw ``os.walk`` to guarantee
    consistent safety semantics across all skill-scanning code paths.
    """
    skills_dir_str = str(skills_dir)
    real_skills_dir = os.path.realpath(skills_dir_str)
    active_org = read_active_org_id(skills_dir)
    org_root = os.path.join(skills_dir_str, ORG_MIRROR_DIR_NAME)
    seen_realpaths: set = set()
    seen_inodes: set = set()

    for root, dirs, files in os.walk(skills_dir_str, followlinks=True):
        # --- containment: skip symlinks pointing outside skills_dir ---
        real_root = os.path.realpath(root)
        if not (real_root == real_skills_dir or
                real_root.startswith(real_skills_dir + os.sep)):
            dirs.clear()
            continue

        # --- depth cap: bound linear-chain traversal (GAP-DEPTH t_5ea62b49) ---
        # A valid skill lives at skills/<category>/<name>/SKILL.md (depth 3).
        # Nested categories like "social-media/twitter" push depth to 4.
        # Cap at MAX_SKILL_DEPTH (10) to prevent DoS via deeply nested dirs
        # that bypass both the inode cycle check and realpath containment.
        try:
            depth = len(Path(root).relative_to(skills_dir_str).parts)
        except ValueError:
            # root is not relative to skills_dir_str (should not happen after
            # containment check, but be defensive)
            depth = 0
        if depth > MAX_SKILL_DEPTH:
            dirs.clear()
            continue

        # --- cycle detection via realpath tracking (all directories) ---
        # Every directory (real or symlink) is tracked by its resolved realpath.
        # This catches mutual A<->B symlink cycles where the second visit to A
        # arrives via a symlink but A was first visited as a real directory.
        # (GAP-CYCLE: walk_skills_safe cycle detection regression, t_00c3f837)
        if real_root in seen_realpaths:
            dirs.clear()
            continue
        seen_realpaths.add(real_root)

        # --- inode tracking for symlinks (belt-and-suspenders) ---
        # Bind mounts share (st_dev, st_ino) with their source but have
        # different realpaths, so the realpath check above already handles them.
        # The inode check here is a secondary guard for edge cases where
        # realpath resolution might differ across mount namespaces.
        # (GAP-1: walk_skills_safe bind-mount false-prune, t_4ff3e086)
        if os.path.islink(root):
            try:
                _st = os.stat(real_root)
            except OSError as e:
                # TOCTOU race: symlink target was removed between os.walk
                # yielding *root* and now (e.g. skill_manage delete, curator
                # prune, or a parallel agent session touching the skill tree).
                # Skip gracefully instead of crashing the entire walk.
                logger.warning(
                    "Broken symlink encountered during skill walk, skipping: %s — %s",
                    real_root, e,
                )
                dirs.clear()
                continue
            _inode_key = (_st.st_dev, _st.st_ino)
            if _inode_key in seen_inodes:
                dirs.clear()
                continue
            seen_inodes.add(_inode_key)

        has_skill_md = "SKILL.md" in files

        # --- org mirror pruning ---
        if root == skills_dir_str and ORG_MIRROR_DIR_NAME in dirs and active_org is None:
            dirs.remove(ORG_MIRROR_DIR_NAME)
        elif root == org_root:
            dirs[:] = [d for d in dirs if d == active_org]

        # --- excluded-dir filtering ---
        dirs[:] = [
            d for d in dirs if not _is_excluded_skill_dir(d, has_skill_md, parent_path=root)
        ]

        yield root, dirs, files


def iter_skill_index_files(skills_dir: Path, filename: str):
    """Walk skills_dir yielding sorted paths matching *filename*.

    Uses the shared walk_skills_safe() for cycle detection and containment.
    """
    matches: list[str] = []
    for root, dirs, files in walk_skills_safe(skills_dir):
        if filename in files:
            matches.append(os.path.join(root, filename))
    for path in sorted(matches):
        yield Path(path)


# ── Namespace helpers for plugin-provided skills ───────────────────────────

_NAMESPACE_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def parse_qualified_name(name: str) -> Tuple[Optional[str], str]:
    """Split ``'namespace:skill-name'`` into ``(namespace, bare_name)``.

    Returns ``(None, name)`` when there is no ``':'``.
    """
    if ":" not in name:
        return None, name
    return tuple(name.split(":", 1))  # type: ignore[return-value]


def is_valid_namespace(candidate: Optional[str]) -> bool:
    """Check whether *candidate* is a valid namespace (``[a-zA-Z0-9_-]+``)."""
    if not candidate:
        return False
    return bool(_NAMESPACE_RE.match(candidate))
