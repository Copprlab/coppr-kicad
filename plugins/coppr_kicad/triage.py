"""Local Coppr CLI Pre-Fab Triage runner and dual-schema JSON parser.

Supports both official Coppr CLI JSON outputs:
  1. `copper.prefab_triage/1` (`copper prefab-triage`)
  2. `coppr.board_review_bundle/1` (`copper review-kicad --input <proj> --no-model`)

Degrades gracefully with an actionable install message when the `copper` CLI is
not installed locally.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .version import WEBSITE_URL

TIER_TITLES = {
    1: "Board-killers / datasheet violations",
    2: "High-risk layout, thermal and bring-up",
    3: "Assembly, DFM and drawing advisories",
    4: "Not verified, by root cause",
}

# Standard PCB reference designator prefixes (avoids matching I2C, SPI1, USB2, QFN32, etc.)
_REFDES_PREFIXES = (
    "IC", "RN", "RV", "FB", "LED", "TVS", "ESD", "CN", "CON", "XTAL",
    "FU", "SW", "TP", "MH", "BT", "BAT", "FL", "PS", "VR", "REG",
    "U", "R", "C", "L", "D", "Q", "M", "J", "P", "X", "Y", "F", "S", "K", "T", "H", "B", "E", "Z",
)
_REFDES_RE = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(_REFDES_PREFIXES) + r")(\d{1,4})(?:[.:][A-Za-z0-9_+-]+)?(?![A-Za-z0-9_])"
)
_NON_REFDES_TOKENS = frozenset({
    "L1", "L2", "L3", "L4",  # layer numbers handled carefully unless standalone subject
    "P1", "P2",  # page citations like p.1 are lowercase, regex is case-sensitive
})


@dataclasses.dataclass
class TriageFinding:
    tier: int
    rank: int
    code: str
    severity: str  # "error" | "warning" | "advisory" | "unverified"
    blocks: bool
    count: int
    title: str
    detail: str
    source: str
    risk: str
    fix: str
    refdes: List[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class TriageReport:
    schema: str
    project: str
    summary: str
    findings: List[TriageFinding] = dataclasses.field(default_factory=list)
    tier_counts: Dict[int, int] = dataclasses.field(default_factory=lambda: {1: 0, 2: 0, 3: 0, 4: 0})
    source_path: Optional[Path] = None

    def by_tier(self, tier: int) -> List[TriageFinding]:
        return [f for f in self.findings if f.tier == tier]


@dataclasses.dataclass
class TriageRunResult:
    available: bool
    cli_path: Optional[Path] = None
    command: List[str] = dataclasses.field(default_factory=list)
    report: Optional[TriageReport] = None
    error: str = ""
    install_hint: str = ""


def extract_refdes_from_text(text: str, *, allow_layer_like: bool = False) -> List[str]:
    """Extract unique PCB reference designators (e.g. U2, C81, J1) in appearance order."""
    if not text:
        return []
    found: List[str] = []
    seen: set[str] = set()
    for match in _REFDES_RE.finditer(text):
        prefix, digits = match.group(1), match.group(2)
        ref = f"{prefix}{digits}"
        if not allow_layer_like and ref in ("L1", "L2", "L3", "L4"):
            # Skip if preceded by 'layer ' or 'inner '
            ctx_start = max(0, match.start() - 12)
            ctx = text[ctx_start : match.start()].lower()
            if "layer" in ctx or "inner" in ctx:
                continue
        if ref not in seen:
            seen.add(ref)
            found.append(ref)
    return found


def _collect_refdes(subjects: Sequence[str], texts: Sequence[str]) -> List[str]:
    ordered: List[str] = []
    seen: set[str] = set()
    for subj in subjects:
        for ref in extract_refdes_from_text(str(subj or ""), allow_layer_like=True):
            if ref not in seen:
                seen.add(ref)
                ordered.append(ref)
    for txt in texts:
        for ref in extract_refdes_from_text(str(txt or ""), allow_layer_like=False):
            if ref not in seen:
                seen.add(ref)
                ordered.append(ref)
    return ordered


def discover_copper_cli(configured_path: str = "") -> Optional[Path]:
    """Locate the local `copper` CLI executable, or return None if not installed."""
    candidates: List[Path] = []
    if configured_path and configured_path.strip():
        candidates.append(Path(configured_path.strip()).expanduser())
    for env_key in ("COPPR_CLI", "COPPER_CLI"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(Path(val).expanduser())
    for name in ("copper", "coppr"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    home = Path.home()
    if os.name == "nt":
        candidates.extend([
            home / ".cargo" / "bin" / "copper.exe",
            home / ".local" / "bin" / "copper.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Coppr" / "copper.exe",
        ])
    else:
        candidates.extend([
            home / ".cargo" / "bin" / "copper",
            home / ".local" / "bin" / "copper",
            Path("/usr/local/bin/copper"),
            Path("/opt/coppr-cli/current/copper"),
        ])

    for cand in candidates:
        try:
            if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
                return cand.resolve()
        except OSError:
            continue
    return None


def parse_prefab_triage_json(data: Dict[str, Any], *, source_path: Optional[Path] = None) -> TriageReport:
    """Parse `copper.prefab_triage/1` JSON into a normalized 4-tier TriageReport."""
    findings: List[TriageFinding] = []
    counts = {1: 0, 2: 0, 3: 0, 4: 0}

    for tier_num, key in ((1, "tier1"), (2, "tier2"), (3, "tier3")):
        entries = data.get(key) or []
        for idx, entry in enumerate(entries, start=1):
            if not isinstance(entry, dict):
                continue
            subjects = [str(s) for s in (entry.get("subjects") or []) if s]
            members = entry.get("members") or []
            member_subjects = [str(m.get("subject") or "") for m in members if isinstance(m, dict)]
            member_msgs = [str(m.get("message") or "") for m in members if isinstance(m, dict)]
            what = str(entry.get("what") or entry.get("code") or "")
            source_obj = entry.get("source")
            if isinstance(source_obj, dict):
                source_text = str(source_obj.get("text") or "")
            else:
                source_text = str(source_obj or "")

            state = str(entry.get("state") or "").lower()
            sev = "error" if (tier_num == 1 or state in ("failed", "error")) else ("advisory" if tier_num == 3 else "warning")
            refs = _collect_refdes(subjects + member_subjects, [what] + member_msgs[:5])
            findings.append(
                TriageFinding(
                    tier=tier_num,
                    rank=int(entry.get("rank") or idx),
                    code=str(entry.get("code") or ""),
                    severity=sev,
                    blocks=bool(entry.get("blocks", False)),
                    count=int(entry.get("count") or 1),
                    title=what,
                    detail=what,
                    source=source_text,
                    risk=str(entry.get("risk") or ""),
                    fix=str(entry.get("fix") or ""),
                    refdes=refs,
                )
            )
            counts[tier_num] += 1

    for idx, bucket in enumerate(data.get("tier4") or [], start=1):
        if not isinstance(bucket, dict):
            continue
        examples = [str(e) for e in (bucket.get("examples") or []) if e]
        cause = str(bucket.get("cause") or "unverified")
        noun = str(bucket.get("noun") or "items")
        why = str(bucket.get("why") or "")
        count = int(bucket.get("count") or 0)
        blocking = int(bucket.get("blocking") or 0)
        title = f"{count} {noun}: {why}" if why else f"{count} {noun} ({cause})"
        refs = _collect_refdes(examples, [])
        findings.append(
            TriageFinding(
                tier=4,
                rank=idx,
                code=cause,
                severity="unverified",
                blocks=blocking > 0,
                count=count,
                title=title,
                detail=f"{why} (blocking gates: {blocking})" if blocking else why,
                source="Not verified (root cause bucket)",
                risk="Coppr could not verify these items from available records.",
                fix=str(bucket.get("resolve") or ""),
                refdes=refs,
            )
        )
        counts[4] += 1

    project = str(data.get("project") or "KiCad project")
    summary = (
        f"Tier 1: {counts[1]} board-killer(s) | Tier 2: {counts[2]} high-risk | "
        f"Tier 3: {counts[3]} advisories | Tier 4: {counts[4]} unverified cause(s)"
    )
    return TriageReport(
        schema=str(data.get("schema") or "copper.prefab_triage/1"),
        project=project,
        summary=summary,
        findings=findings,
        tier_counts=counts,
        source_path=source_path,
    )


def parse_board_review_bundle_json(data: Dict[str, Any], *, source_path: Optional[Path] = None) -> TriageReport:
    """Parse `coppr.board_review_bundle/1` (`copper review-kicad`) into 4-tier TriageReport."""
    findings: List[TriageFinding] = []
    counts = {1: 0, 2: 0, 3: 0, 4: 0}
    tier_ranks = {1: 0, 2: 0, 3: 0, 4: 0}

    for item in data.get("findings") or []:
        if not isinstance(item, dict):
            continue
        raw_tier = str(item.get("tier") or "nice_to_have").lower()
        raw_sev = str(item.get("severity") or "warning").lower()
        category = str(item.get("category") or "").lower()

        if raw_tier == "must_fix" and raw_sev == "error":
            tier_num = 1
            sev = "error"
        elif raw_tier == "must_fix" or category in ("power_wcca", "signal_integrity", "protection_esd", "footprint_mechanical"):
            tier_num = 2
            sev = "warning"
        else:
            tier_num = 3
            sev = "advisory"

        tier_ranks[tier_num] += 1
        counts[tier_num] += 1

        cites = []
        for c in item.get("citations") or []:
            if isinstance(c, dict):
                parts = [str(c.get("source") or "")]
                if c.get("mpn"):
                    parts.append(str(c["mpn"]))
                if c.get("page") is not None:
                    parts.append(f"p.{c['page']}")
                if c.get("note"):
                    parts.append(str(c["note"]))
                cites.append(" — ".join(p for p in parts if p))
        source_text = "; ".join(cites) or str(item.get("category") or "Coppr KiCad Review")

        affected_refs = [str(r) for r in (item.get("affected_refs") or []) if r]
        title = str(item.get("title") or item.get("check_code") or "")
        detail = str(item.get("summary") or title)
        refs = _collect_refdes(affected_refs, [title, detail])

        measured = item.get("measured") if isinstance(item.get("measured"), dict) else {}
        inst_count = int(measured.get("instance_count") or max(1, len(affected_refs)))

        findings.append(
            TriageFinding(
                tier=tier_num,
                rank=tier_ranks[tier_num],
                code=str(item.get("check_code") or item.get("id") or ""),
                severity=sev,
                blocks=(raw_tier == "must_fix"),
                count=inst_count,
                title=title,
                detail=detail,
                source=source_text,
                risk=detail,
                fix=str(item.get("recommendation") or ""),
                refdes=refs,
            )
        )

    coverage = data.get("coverage") if isinstance(data.get("coverage"), dict) else {}
    not_checked = coverage.get("not_checked") or []
    grouped_nc: Dict[str, List[Dict[str, Any]]] = {}
    for nc in not_checked:
        if not isinstance(nc, dict):
            continue
        key = str(nc.get("area") or nc.get("reason") or "not_checked")
        grouped_nc.setdefault(key, []).append(nc)

    for area, items in grouped_nc.items():
        tier_ranks[4] += 1
        counts[4] += 1
        first = items[0]
        subjects = [str(x.get("subject") or "") for x in items if x.get("subject")]
        reason = str(first.get("reason") or area)
        remedy = str(first.get("remedy") or "")
        refs = _collect_refdes(subjects, [])
        findings.append(
            TriageFinding(
                tier=4,
                rank=tier_ranks[4],
                code=area,
                severity="unverified",
                blocks=False,
                count=len(items),
                title=f"{len(items)} not checked ({area}): {reason}",
                detail=reason,
                source="Review coverage gap",
                risk="Not evaluated with current project evidence.",
                fix=remedy,
                refdes=refs,
            )
        )

    board = data.get("board") if isinstance(data.get("board"), dict) else {}
    verdict = data.get("verdict") if isinstance(data.get("verdict"), dict) else {}
    project = str(board.get("name") or "KiCad project")
    summary = str(verdict.get("summary") or (
        f"Tier 1: {counts[1]} | Tier 2: {counts[2]} | Tier 3: {counts[3]} | Tier 4: {counts[4]}"
    ))
    return TriageReport(
        schema=str(data.get("schema") or "coppr.board_review_bundle/1"),
        project=project,
        summary=summary,
        findings=findings,
        tier_counts=counts,
        source_path=source_path,
    )


def parse_triage_json(data: Dict[str, Any], *, source_path: Optional[Path] = None) -> TriageReport:
    """Auto-detect and parse either `copper.prefab_triage/1` or `coppr.board_review_bundle/1`."""
    if not isinstance(data, dict):
        raise ValueError("Triage JSON root must be an object.")
    schema = str(data.get("schema") or "")
    if schema.startswith("copper.prefab_triage") or "tier1" in data:
        return parse_prefab_triage_json(data, source_path=source_path)
    if schema.startswith("coppr.board_review_bundle") or ("findings" in data and "verdict" in data):
        return parse_board_review_bundle_json(data, source_path=source_path)
    raise ValueError(
        f"Unrecognized Coppr triage JSON schema {schema!r}; expected copper.prefab_triage/1 or coppr.board_review_bundle/1."
    )


def load_triage_file(path: Path) -> TriageReport:
    """Load and parse a triage or board-review JSON file from disk."""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    return parse_triage_json(data, source_path=p)


def run_prefab_triage(
    project_dir: Path,
    *,
    configured_cli: str = "",
    offline: bool = False,
    timeout_s: int = 120,
) -> TriageRunResult:
    """Run local Coppr CLI Pre-Fab Triage against a KiCad project directory.

    Never writes into the KiCad project directory; outputs go to a temp folder.
    """
    cli = discover_copper_cli(configured_cli)
    if cli is None:
        return TriageRunResult(
            available=False,
            cli_path=None,
            install_hint=(
                "Coppr CLI (`copper`) was not found on your PATH. "
                f"Install it from {WEBSITE_URL} or set the executable path in Settings, "
                "or open an existing prefab_triage.json / board_review_bundle.json file."
            ),
        )

    proj = Path(project_dir).resolve()
    if not proj.is_dir():
        return TriageRunResult(
            available=True,
            cli_path=cli,
            error=f"KiCad project directory does not exist: {proj}",
        )

    # Check if Coppr readiness reports already exist in this project for `copper prefab-triage`
    readiness_path = proj / "out" / "readiness" / "readiness_report.json"
    layout_path = proj / "out" / "readiness" / "layout_readiness_report.json"
    check_path = proj / "out" / "check_report.json"

    with tempfile.TemporaryDirectory(prefix="coppr-kicad-triage-") as tmp:
        tmp_dir = Path(tmp)
        if readiness_path.is_file() or layout_path.is_file() or check_path.is_file():
            out_json = tmp_dir / "prefab_triage.json"
            cmd = [str(cli), "prefab-triage", "--out", str(out_json)]
            if readiness_path.is_file():
                cmd += ["--readiness", str(readiness_path)]
            if layout_path.is_file():
                cmd += ["--layout", str(layout_path)]
            if check_path.is_file():
                cmd += ["--check", str(check_path)]
            expected_json = out_json
        else:
            out_dir = tmp_dir / "review"
            cmd = [
                str(cli),
                "review-kicad",
                "--input",
                str(proj),
                "--out",
                str(out_dir),
                "--no-model",
                "--format",
                "markdown",
            ]
            if offline:
                cmd.append("--offline")
            expected_json = out_dir / "board_review_bundle.json"

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return TriageRunResult(
                available=True,
                cli_path=cli,
                command=cmd,
                error=f"Coppr CLI timed out after {timeout_s}s.",
            )
        except OSError as exc:
            return TriageRunResult(
                available=True,
                cli_path=cli,
                command=cmd,
                error=f"Failed to execute Coppr CLI ({cli}): {exc}",
            )

        if proc.returncode != 0:
            stderr = (proc.stderr or proc.stdout or "").strip()
            last_line = stderr.splitlines()[-1] if stderr else f"exit code {proc.returncode}"
            return TriageRunResult(
                available=True,
                cli_path=cli,
                command=cmd,
                error=f"Coppr CLI returned exit code {proc.returncode}: {last_line[:300]}",
            )

        if not expected_json.is_file():
            return TriageRunResult(
                available=True,
                cli_path=cli,
                command=cmd,
                error=f"Coppr CLI finished without writing expected report {expected_json.name}.",
            )

        try:
            report = load_triage_file(expected_json)
            report.source_path = None  # Temp file will be removed when context exits
        except Exception as exc:
            return TriageRunResult(
                available=True,
                cli_path=cli,
                command=cmd,
                error=f"Failed to parse Coppr CLI report: {exc}",
            )

    return TriageRunResult(available=True, cli_path=cli, command=cmd, report=report)
