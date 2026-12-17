"""Native wxPython dialog UI for Coppr for KiCad (3 tabs + Settings + Split Inspector).

Pure wxPython + stdlib (zero third-party pip dependencies). All network and CLI
work executes on daemon worker threads with thread-safe wx.CallAfter updates.
"""
from __future__ import annotations

import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import pcb_bridge
from .backend import (
    SCOPE_PCB,
    SCOPE_PROJECT,
    SCOPE_SCHEMATIC,
    KiCadBackend,
    create_backend,
)
from .api import CopprApiClient, CopprApiError, format_cache_source, is_cached_job, playground_run_url
from .auth import AuthError, CopprSession, SessionStatus, SignInCancelled, connection_label, has_cloud_credential
from .config import (
    AUTH_MODE_API_KEY,
    AUTH_MODE_SESSION,
    ConfigError,
    CopprConfig,
    load_config,
    save_config,
    validate_api_url,
    validate_lib_name,
)
from .importer import ImportResult, import_cloud_part, import_export_zip
from .inspector_dialog import DatasheetInspectorDialog
from .inspector_model import format_job_cost_or_cache
from .kicad_sym import infer_reference_prefix
from .theme import (
    PillBadge,
    build_brand_header,
    colour,
    escape_wx_label,
    make_accent_line,
    make_font,
    make_section_label,
    semantic_tone_for_status,
    style_list_row,
    style_primary_button,
    style_readonly_drawer,
)
from .triage import (
    TIER_TITLES,
    VERDICT_LABELS,
    TriageFinding,
    TriageReport,
    discover_adjacent_boms,
    discover_copper_cli,
    discover_project_boards,
    load_triage_file,
    parse_pcb_review_api_result_json,
    plan_review_package,
    run_prefab_triage,
    zip_kicad_project,
)
from .version import CONSOLE_URL, DEFAULT_API_URL, DEFAULT_LIB_NAME, PLUGIN_NAME, WEBSITE_URL, __version__

try:
    import wx  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - exercised outside KiCad
    wx = None  # type: ignore[assignment]


COMMON_CATEGORIES = [
    "",
    "passive.resistor",
    "passive.capacitor",
    "passive.inductor",
    "power.regulator",
    "semiconductor.mosfet",
    "semiconductor.diode",
    "sensor",
    "mcu",
    "connector",
    "integrated_circuit.power_management.converter.buck_regulator",
]


def format_fact_range(fact: Dict[str, Any]) -> str:
    """Format a Coppr Cloud fact's min/typ/max or value cleanly for display."""
    if not isinstance(fact, dict):
        return ""
    if fact.get("kind") != "quantity":
        val = fact.get("value")
        if val is not None:
            return str(val)
        return str(fact.get("printed") or "")
    parts: List[str] = []
    for label in ("min", "typ", "max"):
        v = fact.get(label)
        if v is not None:
            parts.append(f"{label}={v:g}" if isinstance(v, (int, float)) else f"{label}={v}")
    unit = str(fact.get("unit") or "").strip()
    joined = ", ".join(parts) if parts else str(fact.get("printed") or "")
    return f"{joined} {unit}".strip() if unit and joined else joined


def format_cost_summary(cost: Optional[Dict[str, Any]], *, cached: bool = False, cache_source: str = "") -> str:
    """Format a model-free PublicJobCost dict (or cached $0.00 hit) cleanly for UI display."""
    if cached or (isinstance(cost, dict) and bool(cost.get("cached"))):
        src = format_cache_source(cache_source or (cost.get("cache_source") if isinstance(cost, dict) else ""))
        if cache_source or (isinstance(cost, dict) and cost.get("cache_source")):
            return f"CACHED ($0.00 · {src})"
        return "CACHED ($0.00)"
    if not isinstance(cost, dict):
        return "-"
    total = cost.get("total_usd")
    if total is None:
        total = cost.get("cost_usd_raw")
    if total is None:
        return "-"
    tag = " (est.)" if cost.get("estimated") else ""
    breakdown = cost.get("breakdown") if isinstance(cost.get("breakdown"), dict) else {}
    analysis = breakdown.get("analysis_usd")
    ocr = breakdown.get("document_ocr_usd")
    detail = ""
    if analysis is not None and ocr is not None:
        detail = f" [analysis ${float(analysis):.4f}, OCR ${float(ocr):.4f}]"
    return f"${float(total):.4f}{tag}{detail}"


def format_job_progress(job: Dict[str, Any]) -> tuple[int, str]:
    """Return (percent_0_100, status_line) for a JobStatus dict."""
    status = str(job.get("status") or "unknown")
    progress = job.get("progress") if isinstance(job.get("progress"), dict) else {}
    frac = progress.get("fraction")
    if status == "succeeded":
        pct = 100
    elif isinstance(frac, (int, float)):
        pct = max(0, min(100, int(round(float(frac) * 100))))
    else:
        pct = 0

    step = job.get("step") or "-"
    pages = job.get("pages")
    eta = progress.get("estimated_seconds_remaining")
    bits = [f"Status: {status}", f"Step: {step}"]
    if is_cached_job(job):
        src = format_cache_source(job.get("cache_source"))
        bits.append(f"CACHED ($0.00 · {src})")
    if pages:
        bits.append(f"Pages: {pages}")
    if status == "queued" and job.get("queue_position"):
        bits.append(f"Queue #{job['queue_position']}")
    if status == "running" and isinstance(eta, (int, float)) and eta > 0:
        mins, secs = divmod(int(eta), 60)
        bits.append(f"ETA ~{mins}m{secs:02d}s" if mins else f"ETA ~{secs}s")
    if status == "failed" and job.get("error"):
        bits.append(f"Error: {job['error']}")
    return pct, "  |  ".join(bits)


REVIEW_MODE_CHOICES = [
    "Coppr Cloud (Full)",
    "Coppr Cloud (Fast Deterministic)",
    "Local CLI (Offline)",
]


def format_bytes_human(num_bytes: int) -> str:
    """Format byte counts cleanly for review package summaries (e.g. '1.8 MB')."""
    n = max(0, int(num_bytes or 0))
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024.0:.1f} KB"
    return f"{n / (1024.0 * 1024.0):.1f} MB"


def review_mode_display_label(mode: str) -> str:
    if mode == "cloud_full":
        return REVIEW_MODE_CHOICES[0]
    if mode == "cloud_deterministic":
        return REVIEW_MODE_CHOICES[1]
    return REVIEW_MODE_CHOICES[2]


def format_review_progress(review: Dict[str, Any]) -> tuple[int, str]:
    """Return (percent_0_100, status_line) for a Cloud PCB Review status dict."""
    status = str(review.get("status") or "unknown")
    progress = review.get("progress") if isinstance(review.get("progress"), dict) else {}
    frac = progress.get("fraction")
    if status == "succeeded":
        pct = 100
    elif isinstance(frac, (int, float)):
        pct = max(0, min(100, int(round(float(frac) * 100))))
    else:
        pct = 0

    step = review.get("step") or progress.get("step") or "-"
    msg = str(progress.get("message") or "").strip()
    bits = [f"Status: {status}", f"Step: {step}"]
    if msg:
        bits.append(msg)
    verdict = str(review.get("verdict") or "").strip().lower()
    if verdict:
        bits.append(f"Verdict: {VERDICT_LABELS.get(verdict, verdict.upper())}")
    cost_str = format_cost_summary(review.get("cost"))
    if cost_str != "-":
        bits.append(f"Cost: {cost_str}")
    if status == "failed" and review.get("error"):
        bits.append(f"Error: {review['error']}")
    return pct, "  |  ".join(bits)


def format_finding_details(finding: TriageFinding) -> str:
    """Format a TriageFinding with evidence, coordinates, nets, and recommended fix."""
    tier_desc = finding.tier_label or TIER_TITLES.get(finding.tier, "")
    lines = [
        f"Tier {finding.tier} ({tier_desc}) — {finding.code}",
        f"Title: {finding.title}",
    ]
    if finding.detail and finding.detail != finding.title:
        lines.append(f"Summary: {finding.detail}")
    if finding.source:
        lines.append(f"Source: {finding.source}")
    if isinstance(finding.location_mm, dict) and "x" in finding.location_mm and "y" in finding.location_mm:
        layer = finding.location_mm.get("layer") or "F.Cu"
        lines.append(
            f"Location: ({finding.location_mm['x']}, {finding.location_mm['y']}) mm on {layer}"
        )
    if isinstance(finding.evidence, dict):
        measured = finding.evidence.get("measured")
        limit = finding.evidence.get("limit")
        if isinstance(measured, dict) and measured:
            m_txt = ", ".join(f"{k}={v}" for k, v in measured.items())
            lines.append(f"Measured: {m_txt}")
        if isinstance(limit, dict) and limit:
            l_txt = ", ".join(f"{k}={v}" for k, v in limit.items())
            lines.append(f"Limit: {l_txt}")
    if finding.risk and finding.risk != finding.detail:
        lines.append(f"Risk: {finding.risk}")
    if finding.fix:
        lines.append(f"Recommended Fix: {finding.fix}")
    if finding.refdes:
        lines.append(f"Components: {', '.join(finding.refdes)}")
    if finding.nets:
        lines.append(f"Nets: {', '.join(finding.nets)}")
    return "\n".join(lines)


if wx is not None:

    class SettingsDialog(wx.Dialog):
        """Configuration dialog: how to connect (Sign in with Coppr, or a cpr_ API key), API URL, library name,
        and Coppr CLI path."""

        def __init__(
            self,
            parent: Optional[wx.Window],
            config: CopprConfig,
            config_path: Optional[Path] = None,
        ) -> None:
            super().__init__(
                parent,
                title=f"{PLUGIN_NAME} — Settings",
                style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
                size=(700, 600),
            )
            self.SetMinSize((620, 560))
            self._config = config
            self._config_path = config_path
            self._session = CopprSession(config_path)
            self._sign_in_cancel: Optional[threading.Event] = None
            self._closed = False
            self.Bind(wx.EVT_CLOSE, self._on_close)

            panel = wx.Panel(self)
            panel.SetBackgroundColour(colour("canvas_bg"))
            root = wx.BoxSizer(wx.VERTICAL)

            # Editorial charcoal header strip
            hdr, _hdr_bar, _hdr_right = build_brand_header(
                panel,
                title="Settings",
                subtitle="Connect KiCad to Coppr Cloud, Parser API & PCB Review",
                version_tag=f"v{__version__}",
                icon_size=26,
            )
            root.Add(hdr, 0, wx.EXPAND)

            # White form card
            card = wx.Panel(panel)
            card.SetBackgroundColour(colour("card_bg"))
            card_sizer = wx.BoxSizer(wx.VERTICAL)

            grid = wx.FlexGridSizer(cols=2, vgap=11, hgap=12)
            grid.AddGrowableCol(1, 1)

            def _lbl(text: str) -> wx.StaticText:
                st = wx.StaticText(card, label=escape_wx_label(text))
                st.SetForegroundColour(colour("ink"))
                st.SetFont(make_font(st.GetFont(), bold=True))
                return st

            # API URL
            grid.Add(_lbl("Coppr API URL"), 0, wx.ALIGN_CENTER_VERTICAL)
            self._url_ctrl = wx.TextCtrl(card, value=config.api_url or DEFAULT_API_URL)
            self._url_ctrl.SetFont(make_font(self._url_ctrl.GetFont(), mono=True))
            grid.Add(self._url_ctrl, 1, wx.EXPAND)

            # How to connect: a Coppr account sign-in, or an API key (equal options)
            grid.Add(_lbl("Connect with"), 0, wx.ALIGN_CENTER_VERTICAL)
            mode_row = wx.BoxSizer(wx.HORIZONTAL)
            self._mode_session = wx.RadioButton(card, label="Coppr account (Sign in with Coppr)", style=wx.RB_GROUP)
            self._mode_key = wx.RadioButton(card, label="API key (cpr_...)")
            for rb in (self._mode_session, self._mode_key):
                rb.SetForegroundColour(colour("ink"))
                rb.Bind(wx.EVT_RADIOBUTTON, self._on_mode_changed)
                mode_row.Add(rb, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 16)
            if config.auth_mode == AUTH_MODE_SESSION:
                self._mode_session.SetValue(True)
            else:
                self._mode_key.SetValue(True)
            grid.Add(mode_row, 1, wx.EXPAND)

            # Coppr account: signed-in badge (email · organization) + Sign in / reuse / Sign out
            grid.Add(_lbl("Coppr Account"), 0, wx.ALIGN_CENTER_VERTICAL)
            account_col = wx.BoxSizer(wx.VERTICAL)
            self._account_lbl = wx.StaticText(card, label="")
            self._account_lbl.SetFont(make_font(self._account_lbl.GetFont(), bold=True))
            account_col.Add(self._account_lbl, 0, wx.BOTTOM, 6)
            account_btns = wx.BoxSizer(wx.HORIZONTAL)
            self._sign_in_btn = style_primary_button(wx.Button(card, label="Sign in with Coppr"))
            self._sign_in_btn.Bind(wx.EVT_BUTTON, self._on_sign_in)
            self._reuse_btn = wx.Button(card, label="Use my Coppr Desktop / CLI sign-in")
            self._reuse_btn.Bind(wx.EVT_BUTTON, self._on_use_copper_login)
            self._sign_out_btn = wx.Button(card, label="Sign out")
            self._sign_out_btn.Bind(wx.EVT_BUTTON, self._on_sign_out)
            account_btns.Add(self._sign_in_btn, 0, wx.RIGHT, 8)
            account_btns.Add(self._reuse_btn, 0, wx.RIGHT, 8)
            account_btns.Add(self._sign_out_btn, 0)
            account_col.Add(account_btns, 0)
            grid.Add(account_col, 1, wx.EXPAND)

            # API Key (masked + show toggle)
            grid.Add(_lbl("API Key (cpr_...)"), 0, wx.ALIGN_CENTER_VERTICAL)
            key_row = wx.BoxSizer(wx.HORIZONTAL)
            self._key_masked = wx.TextCtrl(card, value=config.api_key, style=wx.TE_PASSWORD)
            self._key_plain = wx.TextCtrl(card, value=config.api_key)
            self._key_plain.SetFont(make_font(self._key_plain.GetFont(), mono=True))
            self._key_plain.Hide()
            self._show_key_cb = wx.CheckBox(card, label="Show")
            self._show_key_cb.SetForegroundColour(colour("ink"))
            self._show_key_cb.Bind(wx.EVT_CHECKBOX, self._on_toggle_show_key)
            key_row.Add(self._key_masked, 1, wx.EXPAND | wx.RIGHT, 8)
            key_row.Add(self._key_plain, 1, wx.EXPAND | wx.RIGHT, 8)
            key_row.Add(self._show_key_cb, 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(key_row, 1, wx.EXPAND)

            # Console link helper
            grid.Add((1, 1), 0)
            console_row = wx.BoxSizer(wx.HORIZONTAL)
            get_key_btn = wx.Button(card, label="Open Coppr Developer Console (copprlab.com/console)")
            get_key_btn.Bind(wx.EVT_BUTTON, lambda _e: webbrowser.open(CONSOLE_URL))
            console_row.Add(get_key_btn, 0)
            grid.Add(console_row, 0)

            # Project library name
            grid.Add(_lbl("Project Library Name"), 0, wx.ALIGN_CENTER_VERTICAL)
            self._lib_ctrl = wx.TextCtrl(card, value=config.default_lib_name or DEFAULT_LIB_NAME)
            self._lib_ctrl.SetFont(make_font(self._lib_ctrl.GetFont(), mono=True))
            grid.Add(self._lib_ctrl, 1, wx.EXPAND)

            # Optional Coppr CLI path
            grid.Add(_lbl("Coppr CLI Path (optional)"), 0, wx.ALIGN_CENTER_VERTICAL)
            cli_row = wx.BoxSizer(wx.HORIZONTAL)
            self._cli_ctrl = wx.TextCtrl(card, value=config.copper_cli_path)
            self._cli_ctrl.SetFont(make_font(self._cli_ctrl.GetFont(), mono=True))
            self._cli_ctrl.SetHint("Optional — only for offline CLI reviews")
            browse_cli_btn = wx.Button(card, label="Browse...")
            browse_cli_btn.Bind(wx.EVT_BUTTON, self._on_browse_cli)
            cli_row.Add(self._cli_ctrl, 1, wx.EXPAND | wx.RIGHT, 8)
            cli_row.Add(browse_cli_btn, 0)
            grid.Add(cli_row, 1, wx.EXPAND)

            card_sizer.Add(grid, 0, wx.EXPAND | wx.ALL, 14)

            # Security notice banner with copper accent edge
            note_box = wx.Panel(card)
            note_box.SetBackgroundColour(colour("card_alt"))
            n_row = wx.BoxSizer(wx.HORIZONTAL)
            n_accent = wx.Panel(note_box, size=(3, -1))
            n_accent.SetBackgroundColour(colour("copper_accent"))
            n_row.Add(n_accent, 0, wx.EXPAND | wx.RIGHT, 10)
            note = wx.StaticText(
                note_box,
                label="Saved in your user profile config folder — never inside KiCad project directories.",
            )
            note.SetForegroundColour(colour("muted"))
            note.SetFont(make_font(note.GetFont(), delta=-1))
            n_row.Add(note, 1, wx.ALIGN_CENTER_VERTICAL | wx.TOP | wx.BOTTOM | wx.RIGHT, 8)
            note_box.SetSizer(n_row)
            card_sizer.Add(note_box, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 14)

            # Test connection row
            test_row = wx.BoxSizer(wx.HORIZONTAL)
            self._test_btn = wx.Button(card, label="Test Connection")
            self._test_btn.Bind(wx.EVT_BUTTON, self._on_test_connection)
            self._status_lbl = wx.StaticText(card, label="")
            self._status_lbl.SetFont(make_font(self._status_lbl.GetFont(), bold=True))
            self._status_lbl.SetForegroundColour(colour("muted"))
            test_row.Add(self._test_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
            test_row.Add(self._status_lbl, 1, wx.ALIGN_CENTER_VERTICAL)
            card_sizer.Add(test_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 14)

            card.SetSizer(card_sizer)
            root.Add(card, 0, wx.EXPAND | wx.ALL, 12)
            root.AddStretchSpacer(1)
            self._refresh_account()

            # OK / Cancel
            btns = wx.StdDialogButtonSizer()
            save_btn = style_primary_button(wx.Button(panel, wx.ID_OK, label="Save"))
            save_btn.SetDefault()
            save_btn.Bind(wx.EVT_BUTTON, self._on_save)
            cancel_btn = wx.Button(panel, wx.ID_CANCEL, label="Cancel")
            btns.AddButton(save_btn)
            btns.AddButton(cancel_btn)
            btns.Realize()
            root.Add(btns, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

            panel.SetSizer(root)
            self.CentreOnParent()

        def _on_close(self, event: Any) -> None:
            self._closed = True
            if self._sign_in_cancel is not None:
                self._sign_in_cancel.set()
            event.Skip()

        # -- Coppr account ------------------------------------------------------------------------------

        def _selected_auth_mode(self) -> str:
            return AUTH_MODE_SESSION if self._mode_session.GetValue() else AUTH_MODE_API_KEY

        def _on_mode_changed(self, _event: Any) -> None:
            self._refresh_account()

        def _refresh_account(self, status: Optional[SessionStatus] = None, note: str = "") -> None:
            if self._closed or not self:
                return
            status = status or self._session.status()
            waiting = self._sign_in_cancel is not None
            if status.signed_in:
                text = f"Signed in · {status.badge}"
                tone = "green_fg" if status.organization_id else "bronze_fg"
            else:
                text = "Not signed in" + (f" — {status.message}" if status.message else "")
                tone = "muted"
            if status.signed_in and status.message:
                text += f" — {status.message}"
            if note:
                text = note
                tone = "bronze_fg"
            self._account_lbl.SetForegroundColour(colour(tone))
            self._account_lbl.SetLabel(escape_wx_label(text))
            self._sign_in_btn.SetLabel("Cancel sign-in" if waiting else "Sign in with Coppr")
            self._reuse_btn.Show(not waiting and not status.signed_in and self._session.copper_login_available())
            self._sign_out_btn.Show(status.signed_in and not waiting)
            self._key_masked.Enable(self._selected_auth_mode() == AUTH_MODE_API_KEY)
            self._key_plain.Enable(self._selected_auth_mode() == AUTH_MODE_API_KEY)
            self._account_lbl.GetParent().Layout()

        def _on_sign_in(self, _event: Any) -> None:
            if self._sign_in_cancel is not None:
                self._sign_in_cancel.set()
                return
            cancel = threading.Event()
            self._sign_in_cancel = cancel
            self._refresh_account(note="Finish signing in in your browser…")
            session = self._session

            def worker() -> None:
                try:
                    status = session.sign_in_with_browser(cancel=cancel)
                    wx.CallAfter(self._finish_account_action, status, "", True)
                except SignInCancelled:
                    wx.CallAfter(self._finish_account_action, None, "", False)
                except AuthError as exc:
                    wx.CallAfter(self._finish_account_action, None, str(exc), False)
                except Exception as exc:  # noqa: BLE001
                    wx.CallAfter(self._finish_account_action, None, f"Sign-in failed: {type(exc).__name__}", False)

            threading.Thread(target=worker, daemon=True, name="coppr-sign-in").start()

        def _on_use_copper_login(self, _event: Any) -> None:
            self._reuse_btn.Disable()
            session = self._session

            def worker() -> None:
                try:
                    status = session.use_copper_login()
                    wx.CallAfter(self._finish_account_action, status, "", True)
                except AuthError as exc:
                    wx.CallAfter(self._finish_account_action, None, str(exc), False)
                except Exception as exc:  # noqa: BLE001
                    wx.CallAfter(self._finish_account_action, None, f"Could not use that sign-in: {type(exc).__name__}", False)

            threading.Thread(target=worker, daemon=True, name="coppr-reuse-sign-in").start()

        def _on_sign_out(self, _event: Any) -> None:
            self._sign_out_btn.Disable()
            session = self._session

            def worker() -> None:    # the server sign-out is a network call: never on the UI thread
                try:
                    warning = session.sign_out() or ""
                except Exception as exc:  # noqa: BLE001
                    warning = f"Sign-out failed: {type(exc).__name__}"
                wx.CallAfter(self._finish_sign_out, warning)

            threading.Thread(target=worker, daemon=True, name="coppr-sign-out").start()

        def _finish_sign_out(self, warning: str) -> None:
            if self._closed or not self:
                return
            self._sign_out_btn.Enable()
            self._refresh_account(note=warning)

        def _finish_account_action(self, status: Optional[SessionStatus], error: str, signed_in: bool) -> None:
            self._sign_in_cancel = None
            if self._closed or not self:
                return
            self._reuse_btn.Enable()
            if signed_in:
                self._mode_session.SetValue(True)
            self._refresh_account(status, note=error)

        def _current_api_key(self) -> str:
            if self._show_key_cb.GetValue():
                return self._key_plain.GetValue().strip()
            return self._key_masked.GetValue().strip()

        def _on_toggle_show_key(self, _event: Any) -> None:
            show = self._show_key_cb.GetValue()
            if show:
                self._key_plain.SetValue(self._key_masked.GetValue())
                self._key_masked.Hide()
                self._key_plain.Show()
            else:
                self._key_masked.SetValue(self._key_plain.GetValue())
                self._key_plain.Hide()
                self._key_masked.Show()
            self._key_masked.GetParent().Layout()

        def _on_browse_cli(self, _event: Any) -> None:
            with wx.FileDialog(self, "Select Coppr CLI executable", style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dlg:
                if dlg.ShowModal() == wx.ID_OK:
                    self._cli_ctrl.SetValue(dlg.GetPath())

        def _build_draft_config(self) -> CopprConfig:
            return CopprConfig(
                api_url=validate_api_url(self._url_ctrl.GetValue()),
                api_key=self._current_api_key(),
                copper_cli_path=self._cli_ctrl.GetValue().strip(),
                default_lib_name=validate_lib_name(self._lib_ctrl.GetValue()),
                request_timeout_s=self._config.request_timeout_s,
                auth_mode=self._selected_auth_mode(),
            )

        def _on_test_connection(self, _event: Any) -> None:
            try:
                draft = self._build_draft_config()
            except ConfigError as exc:
                self._status_lbl.SetForegroundColour(colour("crimson_fg"))
                self._status_lbl.SetLabel(escape_wx_label(str(exc)))
                return
            self._test_btn.Disable()
            self._status_lbl.SetForegroundColour(colour("bronze_fg"))
            self._status_lbl.SetLabel("Testing connection...")

            def worker() -> None:
                ok = False
                try:
                    res = CopprApiClient.from_config(
                        draft, config_path=self._config_path, max_retries=0
                    ).test_connection()
                    msg = str(res.get("message") or "Connected.")
                    ok = bool(res.get("ok", True))
                except CopprApiError as exc:
                    msg = exc.friendly_message
                except Exception as exc:  # noqa: BLE001
                    msg = f"Connection test failed: {exc}"
                wx.CallAfter(self._finish_test, msg, ok)

            threading.Thread(target=worker, daemon=True, name="coppr-test-conn").start()

        def _finish_test(self, message: str, ok: bool = True) -> None:
            if self._closed or not self:
                return
            self._test_btn.Enable()
            self._status_lbl.SetForegroundColour(colour("green_fg") if ok else colour("crimson_fg"))
            self._status_lbl.SetLabel(escape_wx_label(message))
            self.Layout()

        def _on_save(self, _event: Any) -> None:
            try:
                self.updated_config = self._build_draft_config()
            except ConfigError as exc:
                wx.MessageBox(str(exc), "Invalid Settings", wx.OK | wx.ICON_WARNING, parent=self)
                return
            if self._sign_in_cancel is not None:
                self._sign_in_cancel.set()
            self._closed = True
            self.EndModal(wx.ID_OK)


    class PreReviewConfirmDialog(wx.Dialog):
        """Pre-review save guard, active-board / BOM variant disambiguator & upload summary."""

        _NO_BOM_LABEL = "Use schematic/PCB DNP flags only (no BOM CSV)"

        def __init__(
            self,
            parent: Optional[wx.Window],
            *,
            project_dir: Path,
            boards: List[Dict[str, Any]],
            active_board_path: Optional[Path] = None,
            board_is_dirty: bool = False,
            review_mode: str = "cloud_full",
        ) -> None:
            super().__init__(
                parent,
                title=f"{PLUGIN_NAME} — Confirm PCB Design Review",
                style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
                size=(720, 460),
            )
            self.SetMinSize((660, 340))
            self._project_dir = Path(project_dir).resolve()
            self._boards = list(boards)
            self._active_board_path = active_board_path.resolve() if active_board_path is not None else None
            self._board_is_dirty = bool(board_is_dirty)
            self._review_mode = review_mode
            self._is_cloud = review_mode in ("cloud_full", "cloud_deterministic")
            self._files_expanded = False
            self._bom_candidates: List[Path] = []
            self._plan: Optional[Dict[str, Any]] = None
            self._plan_error: str = ""

            self._panel = wx.Panel(self)
            self._panel.SetBackgroundColour(colour("canvas_bg"))
            self._root = wx.BoxSizer(wx.VERTICAL)

            # 1. Editorial charcoal header strip
            hdr, _hdr_bar, _hdr_right = build_brand_header(
                self._panel,
                title="Confirm PCB Review",
                subtitle=f"{self._project_dir.name}  ·  {review_mode_display_label(self._review_mode)}",
                version_tag="CLOUD REVIEW" if self._is_cloud else "LOCAL CLI",
                icon_size=26,
            )
            self._root.Add(hdr, 0, wx.EXPAND)

            # 2. Conditional Unsaved PCB Warning Banner
            self._dirty_banner = wx.Panel(self._panel)
            self._dirty_banner.SetBackgroundColour(colour("bronze_bg"))
            db_row = wx.BoxSizer(wx.HORIZONTAL)
            db_accent = wx.Panel(self._dirty_banner, size=(4, -1))
            db_accent.SetBackgroundColour(colour("copper_accent"))
            db_row.Add(db_accent, 0, wx.EXPAND | wx.RIGHT, 10)
            db_stack = wx.BoxSizer(wx.VERTICAL)
            db_title = wx.StaticText(
                self._dirty_banner,
                label="Unsaved PCB changes detected — Coppr reviews the saved files on disk.",
            )
            db_title.SetFont(make_font(db_title.GetFont(), bold=True))
            db_title.SetForegroundColour(colour("bronze_fg"))
            db_title.Wrap(640)
            db_sub = wx.StaticText(
                self._dirty_banner,
                label=escape_wx_label("Click 'Save PCB & Run Review' below to save the open board before running."),
            )
            db_sub.SetFont(make_font(db_sub.GetFont(), delta=-1))
            db_sub.SetForegroundColour(colour("ink"))
            db_stack.Add(db_title, 0, wx.TOP, 8)
            db_stack.Add(db_sub, 0, wx.TOP | wx.BOTTOM, 4)
            db_row.Add(db_stack, 1, wx.EXPAND | wx.RIGHT, 10)
            self._dirty_banner.SetSizer(db_row)
            self._root.Add(self._dirty_banner, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)

            # 3. Always-visible calm Schematic Save Reminder
            sch_bar = wx.Panel(self._panel)
            sch_bar.SetBackgroundColour(colour("card_alt"))
            sch_row = wx.BoxSizer(wx.HORIZONTAL)
            sch_lbl = wx.StaticText(
                sch_bar,
                label="Make sure Schematic Editor (eeschema) is also saved (Ctrl+S) so schematic and PCB match on disk.",
            )
            sch_lbl.SetFont(make_font(sch_lbl.GetFont(), delta=-1))
            sch_lbl.SetForegroundColour(colour("muted"))
            sch_lbl.Wrap(660)
            sch_row.Add(sch_lbl, 1, wx.ALL, 8)
            sch_bar.SetSizer(sch_row)
            self._root.Add(sch_bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)

            # 4. Main White Review Scope & Upload Summary Card
            card = wx.Panel(self._panel)
            card.SetBackgroundColour(colour("card_bg"))
            card_sizer = wx.BoxSizer(wx.VERTICAL)

            # Conditional Board Selector (shown only if >1 .kicad_pcb discovered)
            self._board_row_panel = wx.Panel(card)
            self._board_row_panel.SetBackgroundColour(colour("card_bg"))
            br_sizer = wx.BoxSizer(wx.HORIZONTAL)
            br_lbl = wx.StaticText(self._board_row_panel, label="Target Board:")
            br_lbl.SetFont(make_font(br_lbl.GetFont(), bold=True))
            br_lbl.SetForegroundColour(colour("ink"))
            br_lbl.SetMinSize((116, -1))
            board_choices = [
                f"{b['rel_path']} (active)" if b.get("is_active") else str(b["rel_path"])
                for b in self._boards
            ]
            self._board_choice = wx.Choice(self._board_row_panel, choices=board_choices)
            if board_choices:
                self._board_choice.SetSelection(0)
            self._board_choice.Bind(wx.EVT_CHOICE, self._on_board_changed)
            br_sizer.Add(br_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            br_sizer.Add(self._board_choice, 1, wx.EXPAND)
            self._board_row_panel.SetSizer(br_sizer)
            card_sizer.Add(self._board_row_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)
            self._board_row_panel.Show(len(self._boards) > 1)

            # Conditional BOM / Variant Selector (shown only if >1 adjacent BOMs for selected board)
            self._bom_row_panel = wx.Panel(card)
            self._bom_row_panel.SetBackgroundColour(colour("card_bg"))
            bm_sizer = wx.BoxSizer(wx.HORIZONTAL)
            bm_lbl = wx.StaticText(self._bom_row_panel, label="BOM / Variant:")
            bm_lbl.SetFont(make_font(bm_lbl.GetFont(), bold=True))
            bm_lbl.SetForegroundColour(colour("ink"))
            bm_lbl.SetMinSize((116, -1))
            self._bom_choice = wx.Choice(self._bom_row_panel, choices=[])
            self._bom_choice.Bind(wx.EVT_CHOICE, lambda _e: self._refresh_plan())
            bm_sizer.Add(bm_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            bm_sizer.Add(self._bom_choice, 1, wx.EXPAND)
            self._bom_row_panel.SetSizer(bm_sizer)
            card_sizer.Add(self._bom_row_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)
            self._bom_row_panel.Hide()

            # Summary Key-Value Grid
            grid = wx.FlexGridSizer(cols=2, vgap=7, hgap=12)
            grid.AddGrowableCol(1, 1)

            def _k_lbl(text: str) -> wx.StaticText:
                st = wx.StaticText(card, label=escape_wx_label(text))
                st.SetForegroundColour(colour("muted"))
                st.SetFont(make_font(st.GetFont(), delta=-1, bold=True))
                st.SetMinSize((112, -1))
                return st

            grid.Add(_k_lbl("Board Scope"), 0, wx.ALIGN_CENTER_VERTICAL)
            self._sum_board_lbl = wx.StaticText(card, label="-")
            self._sum_board_lbl.SetFont(make_font(self._sum_board_lbl.GetFont(), bold=True, mono=True, delta=-1))
            self._sum_board_lbl.SetForegroundColour(colour("ink"))
            grid.Add(self._sum_board_lbl, 1, wx.EXPAND)

            grid.Add(_k_lbl("Review Mode"), 0, wx.ALIGN_CENTER_VERTICAL)
            self._sum_mode_lbl = wx.StaticText(card, label=escape_wx_label(review_mode_display_label(self._review_mode)))
            self._sum_mode_lbl.SetForegroundColour(colour("ink"))
            grid.Add(self._sum_mode_lbl, 1, wx.EXPAND)

            grid.Add(_k_lbl("Package Size"), 0, wx.ALIGN_CENTER_VERTICAL)
            self._sum_size_lbl = wx.StaticText(card, label="-")
            self._sum_size_lbl.SetFont(make_font(self._sum_size_lbl.GetFont(), bold=True, mono=True, delta=-1))
            self._sum_size_lbl.SetForegroundColour(colour("ink"))
            grid.Add(self._sum_size_lbl, 1, wx.EXPAND)

            grid.Add(_k_lbl("BOM Source"), 0, wx.ALIGN_CENTER_VERTICAL)
            self._sum_bom_lbl = wx.StaticText(card, label="-")
            self._sum_bom_lbl.SetForegroundColour(colour("ink"))
            grid.Add(self._sum_bom_lbl, 1, wx.EXPAND)

            card_sizer.Add(grid, 0, wx.EXPAND | wx.ALL, 12)

            # Privacy assurance line (Cloud modes)
            if self._is_cloud:
                priv_lbl = wx.StaticText(
                    card,
                    label="Private review; .git, backups, binaries, and .env/secrets are excluded.",
                )
                priv_lbl.SetFont(make_font(priv_lbl.GetFont(), delta=-1))
                priv_lbl.SetForegroundColour(colour("green_fg"))
                card_sizer.Add(priv_lbl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            # Collapsible file list toggle + read-only monospace list
            self._toggle_files_btn = wx.Button(card, label="Show files to upload (0)")
            self._toggle_files_btn.SetFont(make_font(self._toggle_files_btn.GetFont(), delta=-1))
            self._toggle_files_btn.Bind(wx.EVT_BUTTON, self._on_toggle_files)
            card_sizer.Add(self._toggle_files_btn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            self._files_txt = wx.TextCtrl(
                card,
                style=wx.TE_MULTILINE | wx.TE_READONLY,
                size=(-1, 132),
            )
            style_readonly_drawer(self._files_txt, mono=True)
            self._files_txt.Hide()
            card_sizer.Add(self._files_txt, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

            card.SetSizer(card_sizer)
            self._card = card
            self._root.Add(card, 1, wx.EXPAND | wx.ALL, 12)

            # 5. Footer action buttons
            btn_row = wx.BoxSizer(wx.HORIZONTAL)
            self._err_lbl = wx.StaticText(self._panel, label="")
            self._err_lbl.SetForegroundColour(colour("crimson_fg"))
            cancel_btn = wx.Button(self._panel, wx.ID_CANCEL, label="Cancel")
            self._confirm_btn = style_primary_button(wx.Button(self._panel, wx.ID_OK, label="Upload && Run Review"))
            self._confirm_btn.Bind(wx.EVT_BUTTON, self._on_confirm)
            btn_row.Add(self._err_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
            btn_row.Add(cancel_btn, 0, wx.RIGHT, 8)
            btn_row.Add(self._confirm_btn, 0)
            self._root.Add(btn_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

            self._panel.SetSizer(self._root)
            dlg_sizer = wx.BoxSizer(wx.VERTICAL)
            dlg_sizer.Add(self._panel, 1, wx.EXPAND)
            self.SetSizer(dlg_sizer)
            self._sync_bom_choices_for_selected_board()
            self._refresh_plan()
            self.CentreOnParent()

        def _selected_board_entry(self) -> Dict[str, Any]:
            idx = self._board_choice.GetSelection()
            if idx < 0 or idx >= len(self._boards):
                idx = 0
            return self._boards[idx]

        def _needs_pcb_save(self) -> bool:
            if not self._board_is_dirty or self._active_board_path is None:
                return False
            sel_path = self._selected_board_entry()["path"]
            return Path(sel_path).resolve() == self._active_board_path

        def _selected_bom_options(self) -> tuple[Optional[Path], bool]:
            if len(self._bom_candidates) <= 1:
                return (self._bom_candidates[0] if len(self._bom_candidates) == 1 else None), True
            idx = self._bom_choice.GetSelection()
            if 0 <= idx < len(self._bom_candidates):
                return self._bom_candidates[idx], True
            return None, False

        def _sync_bom_choices_for_selected_board(self) -> None:
            board_path = self._selected_board_entry()["path"]
            self._bom_candidates = discover_adjacent_boms(board_path)
            if len(self._bom_candidates) > 1:
                choices = [p.name for p in self._bom_candidates] + [self._NO_BOM_LABEL]
                self._bom_choice.SetItems(choices)
                self._bom_choice.SetSelection(0)
                self._bom_row_panel.Show()
            else:
                self._bom_choice.SetItems([])
                self._bom_row_panel.Hide()

        def _on_board_changed(self, _event: Any) -> None:
            self._sync_bom_choices_for_selected_board()
            self._refresh_plan()

        def _on_toggle_files(self, _event: Any) -> None:
            self.set_files_expanded(not self._files_expanded)

        def set_files_expanded(self, expanded: bool) -> None:
            self._files_expanded = bool(expanded)
            self._files_txt.Show(self._files_expanded)
            self._update_toggle_label()
            self._relayout_dialog()

        def _update_toggle_label(self) -> None:
            count = self._plan["file_count"] if self._plan else 0
            prefix = "Hide" if self._files_expanded else "Show"
            verb = "files to upload" if self._is_cloud else "files in review scope"
            arrow = "v" if self._files_expanded else ">"
            self._toggle_files_btn.SetLabel(escape_wx_label(f"{arrow} {prefix} {verb} ({count})"))

        def _relayout_dialog(self) -> None:
            self._card.Layout()
            self._panel.Layout()
            best = self._panel.GetBestSize()
            cur_w, _cur_h = self.GetClientSize()
            target_w = max(720, cur_w, best.GetWidth() + 8)
            target_h = max(320, min(720, best.GetHeight() + 6))
            self.SetClientSize((target_w, target_h))
            self.Layout()
            self.Refresh()

        def _refresh_plan(self) -> None:
            board_entry = self._selected_board_entry()
            target_pcb: Path = board_entry["path"]
            selected_bom, include_boms = self._selected_bom_options()

            needs_save = self._needs_pcb_save()
            self._dirty_banner.Show(needs_save)

            try:
                plan = plan_review_package(
                    self._project_dir,
                    target_pcb=target_pcb,
                    selected_bom=selected_bom,
                    include_boms=include_boms,
                )
                self._plan = plan
                self._plan_error = ""
            except Exception as exc:  # noqa: BLE001
                self._plan = None
                self._plan_error = str(exc)

            if self._plan is not None:
                p = self._plan
                active_tag = " (active)" if board_entry.get("is_active") else ""
                excl_boards = len(p["other_boards"])
                board_note = f"  ·  {excl_boards} sibling board(s) excluded" if excl_boards else ""
                self._sum_board_lbl.SetLabel(escape_wx_label(f"{p['board_rel']}{active_tag}{board_note}"))

                size_str = format_bytes_human(p["uncompressed_bytes"])
                excl_n = len(p["skipped_excluded"])
                excl_note = f"  ({excl_n} excluded)" if excl_n else ""
                self._sum_size_lbl.SetLabel(escape_wx_label(f"{p['file_count']} files · {size_str}{excl_note}"))

                if not include_boms:
                    bom_txt = "Schematic / PCB (dnp yes) flags only (BOM CSV excluded)"
                elif selected_bom is not None:
                    bom_txt = selected_bom.name
                else:
                    bom_txt = "None adjacent (using schematic / PCB fields)"
                self._sum_bom_lbl.SetLabel(escape_wx_label(bom_txt))

                max_rel = min(46, max((len(rel) for _, rel, _ in p["selected_entries"]), default=20))
                file_lines = [
                    f"{rel:<{max_rel}}  {format_bytes_human(sz):>9}"
                    for _, rel, sz in p["selected_entries"]
                ]
                self._files_txt.SetValue("\n".join(file_lines))
                self._err_lbl.SetLabel("")
                self._confirm_btn.Enable(True)
            else:
                self._sum_board_lbl.SetLabel(escape_wx_label(str(board_entry.get("rel_path") or target_pcb.name)))
                self._sum_size_lbl.SetLabel("Unavailable")
                self._sum_bom_lbl.SetLabel("-")
                self._files_txt.SetValue(self._plan_error)
                self._err_lbl.SetLabel(escape_wx_label(self._plan_error))
                self._confirm_btn.Enable(False)

            if needs_save:
                self._confirm_btn.SetLabel("Save PCB && Run Review")
            elif self._is_cloud:
                self._confirm_btn.SetLabel("Upload && Run Review")
            else:
                self._confirm_btn.SetLabel("Run Local Review")

            self._update_toggle_label()
            self._relayout_dialog()

        def _on_confirm(self, _event: Any) -> None:
            if self._plan is None:
                wx.MessageBox(
                    self._plan_error or "Could not build review package plan.",
                    "Cannot Run Review",
                    wx.OK | wx.ICON_ERROR,
                    parent=self,
                )
                return
            self.EndModal(wx.ID_OK)

        def get_selection(self) -> Dict[str, Any]:
            board_entry = self._selected_board_entry()
            selected_bom, include_boms = self._selected_bom_options()
            return {
                "target_pcb": board_entry["path"],
                "selected_bom": selected_bom,
                "include_boms": include_boms,
                "save_board_first": self._needs_pcb_save(),
                "plan": self._plan,
            }


    class CopprDialog(wx.Dialog):
        """Main Coppr for KiCad dialog with Cloud Parts, Parse Datasheet, and Pre-Fab Triage tabs."""

        def __init__(
            self,
            parent: Optional[wx.Window],
            *,
            board: Any = None,
            backend: Optional[KiCadBackend] = None,
            initial_tab: Optional[int] = None,
            config_path: Optional[Path] = None,
        ) -> None:
            super().__init__(
                parent,
                title=f"{PLUGIN_NAME} v{__version__}",
                style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.MAXIMIZE_BOX,
                size=(1060, 735),
            )
            self.SetMinSize((860, 600))
            self._backend: KiCadBackend = create_backend(board=board, backend=backend)
            self._board = getattr(self._backend, "board", board)
            self._initial_tab = initial_tab
            self._config_path = config_path
            self._config = load_config(config_path)
            self._closed = False

            # Tab 1 state
            self._search_results: List[Dict[str, Any]] = []
            self._selected_part: Optional[Dict[str, Any]] = None
            self._cloud_import_result: Optional[ImportResult] = None

            # Tab 2 state
            self._jobs: List[Dict[str, Any]] = []
            self._selected_job_id: Optional[str] = None
            self._selected_job: Optional[Dict[str, Any]] = None
            self._selected_job_live: Optional[Dict[str, Any]] = None
            self._live_etag: Optional[str] = None
            self._job_import_result: Optional[ImportResult] = None
            self._poll_timer = wx.Timer(self)
            self.Bind(wx.EVT_TIMER, self._on_poll_timer, self._poll_timer)

            # Tab 3 state
            self._triage_report: Optional[TriageReport] = None
            self._visible_findings: List[TriageFinding] = []
            self._active_review_id: Optional[str] = None
            self._review_poll_timer = wx.Timer(self)
            self.Bind(wx.EVT_TIMER, self._on_review_poll_timer, self._review_poll_timer)

            self.Bind(wx.EVT_CLOSE, self._on_close)

            self._build_ui()
            self._refresh_header_status()
            self._refresh_cli_status()
            self._select_default_review_mode()
            self.CentreOnParent()

        # -- Lifecycle & thread-safe helpers ----------------------------------

        def _on_close(self, event: Any) -> None:
            self._closed = True
            if self._poll_timer.IsRunning():
                self._poll_timer.Stop()
            if self._review_poll_timer.IsRunning():
                self._review_poll_timer.Stop()
            event.Skip()

        def _safe_ui(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
            def _run() -> None:
                if self._closed or not self:
                    return
                fn(*args, **kwargs)

            wx.CallAfter(_run)

        def _run_async(
            self,
            name: str,
            task: Callable[[], Any],
            on_success: Callable[[Any], None],
            on_error: Callable[[Exception], None],
        ) -> None:
            def _worker() -> None:
                try:
                    value = task()
                except Exception as exc:  # noqa: BLE001
                    self._safe_ui(on_error, exc)
                    return
                self._safe_ui(on_success, value)

            threading.Thread(target=_worker, daemon=True, name=f"coppr-{name}").start()

        def _api_client(self) -> CopprApiClient:
            return CopprApiClient.from_config(self._config, config_path=self._config_path)

        def _has_cloud_credential(self) -> bool:
            return has_cloud_credential(self._config.auth_mode, self._config.api_key, self._config_path)

        def _resolve_project_dir(self, prompt_if_missing: bool = True) -> Optional[Path]:
            proj = self._backend.get_project_dir()
            if proj is not None:
                return proj
            if not prompt_if_missing:
                return None
            with wx.DirDialog(
                self,
                "Choose Target KiCad Project Folder",
                style=wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST,
            ) as dlg:
                if dlg.ShowModal() == wx.ID_OK:
                    return Path(dlg.GetPath())
            return None

        # -- UI Construction --------------------------------------------------

        def _build_ui(self) -> None:
            panel = wx.Panel(self)
            panel.SetBackgroundColour(colour("canvas_bg"))
            root = wx.BoxSizer(wx.VERTICAL)

            # Editorial Charcoal Brand Header Strip with real Coppr squircle icon + copper rule
            hdr, hdr_bar, hdr_right = build_brand_header(
                panel,
                title=PLUGIN_NAME,
                version_tag=f"v{__version__}",
                icon_size=30,
            )
            self._project_pill = PillBadge(
                hdr_bar,
                "Project: none",
                bg_name="header_pill_bg",
                fg_name="header_pill_fg",
                bold=False,
                mono=True,
            )
            self._conn_pill = PillBadge(
                hdr_bar,
                "● Not configured",
                bg_name="dark_amber_bg",
                fg_name="dark_amber_fg",
                bold=True,
                mono=True,
            )
            console_btn = wx.Button(hdr_bar, label="Console")
            console_btn.Bind(wx.EVT_BUTTON, lambda _e: webbrowser.open(CONSOLE_URL))
            settings_btn = wx.Button(hdr_bar, label="Settings...")
            settings_btn.Bind(wx.EVT_BUTTON, self._on_open_settings)

            hdr_right.Add(self._project_pill, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            hdr_right.AddStretchSpacer(1)
            hdr_right.Add(self._conn_pill, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
            hdr_right.Add(console_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
            hdr_right.Add(settings_btn, 0, wx.ALIGN_CENTER_VERTICAL)
            root.Add(hdr, 0, wx.EXPAND)

            # Main 3-tab notebook
            self._notebook = wx.Notebook(panel)
            self._notebook.AddPage(self._build_cloud_tab(self._notebook), "Cloud Parts")
            self._notebook.AddPage(self._build_parse_tab(self._notebook), "Parse Datasheet")
            self._notebook.AddPage(self._build_triage_tab(self._notebook), "Pre-Fab Triage")
            if self._initial_tab is not None and 0 <= int(self._initial_tab) < self._notebook.GetPageCount():
                self._notebook.SetSelection(int(self._initial_tab))
            root.Add(self._notebook, 1, wx.EXPAND | wx.ALL, 12)

            # Clean footer hairline + status bar + Close button
            root.Add(make_accent_line(panel, height=1, colour_name="rule"), 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)
            footer = wx.BoxSizer(wx.HORIZONTAL)
            self._status_bar_lbl = wx.StaticText(panel, label="Ready.")
            self._status_bar_lbl.SetForegroundColour(colour("muted"))
            close_btn = wx.Button(panel, wx.ID_CLOSE, label="Close")
            close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
            footer.Add(self._status_bar_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
            footer.Add(close_btn, 0)
            root.Add(footer, 0, wx.EXPAND | wx.ALL, 10)

            panel.SetSizer(root)

        def _set_status(self, text: str) -> None:
            self._status_bar_lbl.SetLabel(escape_wx_label(text))

        def _refresh_header_status(self) -> None:
            proj = self._backend.get_project_dir()
            scope_suffix = ""
            if self._backend.backend_name == "ipc":
                if self._backend.scope == SCOPE_SCHEMATIC:
                    scope_suffix = " · Schematic"
                elif self._backend.scope == SCOPE_PCB:
                    scope_suffix = " · PCB"
                elif self._backend.scope == SCOPE_PROJECT:
                    scope_suffix = " · Project"
            if proj:
                self._project_pill.set_text(f"Project: {proj.name}{scope_suffix}")
            else:
                self._project_pill.set_text(f"Project: none open{scope_suffix}")
            status = CopprSession(self._config_path).status() if self._config.auth_mode == AUTH_MODE_SESSION else None
            label, connected = connection_label(self._config.auth_mode, self._config.api_key, status)
            if connected:
                self._conn_pill.set_text(label, bg_name="dark_green_bg", fg_name="dark_green_fg")
            else:
                self._conn_pill.set_text(label, bg_name="dark_amber_bg", fg_name="dark_amber_fg")

        # -- Tab 1: Cloud Parts -----------------------------------------------

        def _build_cloud_tab(self, parent: wx.Window) -> wx.Panel:
            tab = wx.Panel(parent)
            tab.SetBackgroundColour(colour("canvas_bg"))
            sizer = wx.BoxSizer(wx.VERTICAL)

            # Clean white lookup card
            search_card = wx.Panel(tab)
            search_card.SetBackgroundColour(colour("card_bg"))
            sc_sizer = wx.BoxSizer(wx.VERTICAL)

            mpn_row = wx.BoxSizer(wx.HORIZONTAL)
            mpn_lbl = wx.StaticText(search_card, label="MPN:")
            mpn_lbl.SetForegroundColour(colour("ink"))
            mpn_lbl.SetFont(make_font(mpn_lbl.GetFont(), bold=True))
            mpn_row.Add(mpn_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            self._mpn_ctrl = wx.TextCtrl(search_card, style=wx.TE_PROCESS_ENTER)
            self._mpn_ctrl.SetFont(make_font(self._mpn_ctrl.GetFont(), mono=True))
            self._mpn_ctrl.SetHint("e.g. ESP32-S3-WROOM-1, ICM-42688-P, USB4105-GF-A")
            self._mpn_ctrl.Bind(wx.EVT_TEXT_ENTER, self._on_lookup_mpn)
            self._lookup_btn = style_primary_button(wx.Button(search_card, label="Lookup MPN"))
            self._lookup_btn.Bind(wx.EVT_BUTTON, self._on_lookup_mpn)
            mpn_row.Add(self._mpn_ctrl, 1, wx.EXPAND | wx.RIGHT, 8)
            mpn_row.Add(self._lookup_btn, 0)
            sc_sizer.Add(mpn_row, 0, wx.EXPAND | wx.ALL, 10)

            cat_row = wx.BoxSizer(wx.HORIZONTAL)
            cat_lbl = wx.StaticText(search_card, label="Category:")
            cat_lbl.SetForegroundColour(colour("ink"))
            cat_lbl.SetFont(make_font(cat_lbl.GetFont(), bold=True))
            cat_row.Add(cat_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            self._cat_combo = wx.ComboBox(search_card, choices=COMMON_CATEGORIES, style=wx.CB_DROPDOWN)
            self._include_review_cb = wx.CheckBox(search_card, label="Include needs_review")
            self._include_review_cb.SetForegroundColour(colour("ink"))
            self._include_review_cb.SetValue(True)
            self._search_cat_btn = wx.Button(search_card, label="Search Category")
            self._search_cat_btn.Bind(wx.EVT_BUTTON, self._on_search_category)
            cat_row.Add(self._cat_combo, 1, wx.EXPAND | wx.RIGHT, 10)
            cat_row.Add(self._include_review_cb, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
            cat_row.Add(self._search_cat_btn, 0)
            sc_sizer.Add(cat_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            search_card.SetSizer(sc_sizer)
            sizer.Add(search_card, 0, wx.EXPAND | wx.ALL, 10)

            # Results list
            self._results_list = wx.ListCtrl(tab, style=wx.LC_REPORT | wx.LC_SINGLE_SEL, size=(-1, 132))
            for col_idx, (heading, width) in enumerate([
                ("MPN", 200),
                ("Manufacturer", 170),
                ("Lifecycle", 92),
                ("Description", 520),
            ]):
                self._results_list.InsertColumn(col_idx, heading, width=width)
            self._results_list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_select_search_result)
            sizer.Add(self._results_list, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            # Editorial selected-part summary strip with copper accent bar
            hdr_card = wx.Panel(tab)
            hdr_card.SetBackgroundColour(colour("card_bg"))
            hc_row = wx.BoxSizer(wx.HORIZONTAL)
            hc_bar = wx.Panel(hdr_card, size=(3, -1))
            hc_bar.SetBackgroundColour(colour("copper_accent"))
            hc_row.Add(hc_bar, 0, wx.EXPAND | wx.RIGHT, 10)
            self._part_header_lbl = wx.StaticText(
                hdr_card,
                label="Look up an MPN or search a category to inspect verified specs and pins.",
            )
            self._part_header_lbl.SetForegroundColour(colour("ink"))
            self._part_header_lbl.SetFont(make_font(self._part_header_lbl.GetFont(), bold=True))
            hc_row.Add(self._part_header_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.TOP | wx.BOTTOM | wx.RIGHT, 7)
            hdr_card.SetSizer(hc_row)
            sizer.Add(hdr_card, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            detail_nb = wx.Notebook(tab)

            # Sub-tab: Specs
            specs_panel = wx.Panel(detail_nb)
            specs_panel.SetBackgroundColour(colour("card_bg"))
            specs_sizer = wx.BoxSizer(wx.VERTICAL)
            self._specs_list = wx.ListCtrl(specs_panel, style=wx.LC_REPORT)
            for idx, (heading, width) in enumerate([
                ("Fact Key", 270),
                ("Value", 190),
                ("Status", 100),
                ("Printed / Source Citation", 415),
            ]):
                self._specs_list.InsertColumn(idx, heading, width=width)
            specs_sizer.Add(self._specs_list, 1, wx.EXPAND)
            specs_panel.SetSizer(specs_sizer)
            detail_nb.AddPage(specs_panel, "Verified Specs")

            # Sub-tab: Pins
            pins_panel = wx.Panel(detail_nb)
            pins_panel.SetBackgroundColour(colour("card_bg"))
            pins_sizer = wx.BoxSizer(wx.VERTICAL)
            self._pins_list = wx.ListCtrl(pins_panel, style=wx.LC_REPORT)
            for idx, (heading, width) in enumerate([
                ("Pin #", 80),
                ("Pin Name", 220),
                ("Electrical Type", 150),
                ("Signal Roles", 440),
            ]):
                self._pins_list.InsertColumn(idx, heading, width=width)
            pins_sizer.Add(self._pins_list, 1, wx.EXPAND)
            pins_panel.SetSizer(pins_sizer)
            detail_nb.AddPage(pins_panel, "Pins")

            # Sub-tab: Orderables
            ord_panel = wx.Panel(detail_nb)
            ord_panel.SetBackgroundColour(colour("card_bg"))
            ord_sizer = wx.BoxSizer(wx.VERTICAL)
            self._orderables_list = wx.ListCtrl(ord_panel, style=wx.LC_REPORT)
            for idx, (heading, width) in enumerate([
                ("Ordering Code", 250),
                ("Package Code", 200),
                ("Temp Grade", 180),
                ("Lifecycle", 120),
            ]):
                self._orderables_list.InsertColumn(idx, heading, width=width)
            ord_sizer.Add(self._orderables_list, 1, wx.EXPAND)
            ord_panel.SetSizer(ord_sizer)
            detail_nb.AddPage(ord_panel, "Orderables")

            sizer.Add(detail_nb, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            # Action buttons
            act_row = wx.BoxSizer(wx.HORIZONTAL)
            self._add_sym_btn = style_primary_button(wx.Button(tab, label="Add Symbol to Project"))
            self._add_sym_btn.Disable()
            self._add_sym_btn.Bind(wx.EVT_BUTTON, self._on_add_cloud_symbol)
            self._place_cloud_sym_btn = wx.Button(tab, label="Place on Schematic")
            self._place_cloud_sym_btn.Disable()
            self._place_cloud_sym_btn.SetToolTip(
                "Place the imported symbol directly onto the open KiCad 11 Schematic Editor sheet via IPC."
            )
            self._place_cloud_sym_btn.Bind(wx.EVT_BUTTON, self._on_place_cloud_symbol)
            self._place_cloud_fp_btn = wx.Button(tab, label="Place on PCB")
            self._place_cloud_fp_btn.Disable()
            self._place_cloud_fp_btn.SetToolTip(
                "Enabled only when a verified footprint is installed (Coppr Cloud /v1/parts never fabricates footprints)."
            )
            self._place_cloud_fp_btn.Bind(wx.EVT_BUTTON, self._on_place_cloud_footprint)
            act_row.Add(self._add_sym_btn, 0, wx.RIGHT, 8)
            act_row.Add(self._place_cloud_sym_btn, 0, wx.RIGHT, 8)
            act_row.Add(self._place_cloud_fp_btn, 0)
            sizer.Add(act_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            tab.SetSizer(sizer)
            return tab

        def _populate_part_details(self, part: Dict[str, Any]) -> None:
            self._selected_part = part
            self._cloud_import_result = None
            rev = part.get("revision") if isinstance(part.get("revision"), dict) else {}
            ver = rev.get("verification_status") or "unknown"
            rev_id = rev.get("id")
            hdr = (
                f"{part.get('manufacturer') or ''} {part.get('mpn') or ''}  |  "
                f"Revision: {rev.get('label') or rev_id or '-'}  |  "
                f"Verification: {ver}  |  "
                f"Specs: {len(part.get('facts') or [])}  |  Pins: {len(part.get('pins') or [])}"
            )
            self._part_header_lbl.SetLabel(escape_wx_label(hdr))
            self._part_header_lbl.SetForegroundColour(
                colour("green_fg") if str(ver).lower() == "verified" else colour("ink")
            )

            self._specs_list.DeleteAllItems()
            for fact in part.get("facts") or []:
                if not isinstance(fact, dict):
                    continue
                status = str(fact.get("status") or "")
                row = self._specs_list.InsertItem(self._specs_list.GetItemCount(), str(fact.get("key") or ""))
                self._specs_list.SetItem(row, 1, format_fact_range(fact))
                self._specs_list.SetItem(row, 2, status)
                printed = str(fact.get("printed") or "")
                cond = fact.get("conditions")
                if not printed and isinstance(cond, dict) and cond:
                    printed = ", ".join(f"{k}={v}" for k, v in list(cond.items())[:3])
                self._specs_list.SetItem(row, 3, printed)
                style_list_row(self._specs_list, row, tone=semantic_tone_for_status(status))

            self._pins_list.DeleteAllItems()
            for pin in part.get("pins") or []:
                if not isinstance(pin, dict):
                    continue
                row = self._pins_list.InsertItem(
                    self._pins_list.GetItemCount(),
                    str(pin.get("pin_number") or pin.get("number") or ""),
                )
                self._pins_list.SetItem(row, 1, str(pin.get("pin_name") or pin.get("name") or ""))
                self._pins_list.SetItem(row, 2, str(pin.get("electrical_type") or "unspecified"))
                roles = pin.get("signal_roles") or []
                self._pins_list.SetItem(row, 3, ", ".join(str(r) for r in roles) if isinstance(roles, list) else str(roles))
                style_list_row(self._pins_list, row, tone="neutral")

            self._orderables_list.DeleteAllItems()
            for orderable in part.get("orderables") or []:
                if not isinstance(orderable, dict):
                    continue
                lc = str(orderable.get("lifecycle") or "")
                row = self._orderables_list.InsertItem(
                    self._orderables_list.GetItemCount(),
                    str(orderable.get("code") or ""),
                )
                self._orderables_list.SetItem(row, 1, str(orderable.get("package_code") or ""))
                self._orderables_list.SetItem(row, 2, str(orderable.get("temperature_grade") or ""))
                self._orderables_list.SetItem(row, 3, lc)
                style_list_row(self._orderables_list, row, tone=semantic_tone_for_status(lc))

            self._add_sym_btn.Enable()
            self._place_cloud_sym_btn.Disable()
            self._place_cloud_fp_btn.Disable()

        def _on_lookup_mpn(self, _event: Any) -> None:
            mpn = self._mpn_ctrl.GetValue().strip()
            if not mpn:
                wx.MessageBox("Enter an MPN to look up.", PLUGIN_NAME, wx.OK | wx.ICON_INFORMATION, parent=self)
                return
            self._lookup_btn.Disable()
            self._set_status(f"Looking up {mpn} in Coppr Cloud...")

            def on_ok(part: Dict[str, Any]) -> None:
                self._lookup_btn.Enable()
                self._search_results = [part]
                self._results_list.DeleteAllItems()
                lc = str(part.get("lifecycle_status") or "")
                row = self._results_list.InsertItem(0, str(part.get("mpn") or ""))
                self._results_list.SetItem(row, 1, str(part.get("manufacturer") or ""))
                self._results_list.SetItem(row, 2, lc)
                self._results_list.SetItem(row, 3, str(part.get("description") or ""))
                style_list_row(self._results_list, row, tone=semantic_tone_for_status(lc))
                self._populate_part_details(part)
                self._set_status(f"Loaded {part.get('mpn')} from Coppr Cloud.")

            def on_err(exc: Exception) -> None:
                self._lookup_btn.Enable()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_status(msg)
                wx.MessageBox(msg, "Cloud Lookup Failed", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async("lookup-mpn", lambda: self._api_client().get_part(mpn), on_ok, on_err)

        def _on_search_category(self, _event: Any) -> None:
            category = self._cat_combo.GetValue().strip() or None
            include_review = self._include_review_cb.GetValue()
            self._search_cat_btn.Disable()
            self._set_status(f"Searching Coppr Cloud ({category or 'all categories'})...")

            def on_ok(resp: Dict[str, Any]) -> None:
                self._search_cat_btn.Enable()
                rows = resp.get("results") or []
                self._search_results = rows
                self._results_list.DeleteAllItems()
                for item in rows:
                    lc = str(item.get("lifecycle_status") or "")
                    row = self._results_list.InsertItem(self._results_list.GetItemCount(), str(item.get("mpn") or ""))
                    self._results_list.SetItem(row, 1, str(item.get("manufacturer") or ""))
                    self._results_list.SetItem(row, 2, lc)
                    self._results_list.SetItem(row, 3, str(item.get("description") or ""))
                    style_list_row(self._results_list, row, tone=semantic_tone_for_status(lc))
                self._set_status(f"Found {len(rows)} published part(s).")

            def on_err(exc: Exception) -> None:
                self._search_cat_btn.Enable()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_status(msg)
                wx.MessageBox(msg, "Category Search Failed", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async(
                "search-parts",
                lambda: self._api_client().search_parts(
                    category=category,
                    requirements=[],
                    include_review=include_review,
                    limit=50,
                ),
                on_ok,
                on_err,
            )

        def _on_select_search_result(self, event: Any) -> None:
            idx = event.GetIndex()
            if idx < 0 or idx >= len(self._search_results):
                return
            item = self._search_results[idx]
            mpn = str(item.get("mpn") or "").strip()
            if not mpn:
                return
            if "pins" in item and "facts" in item:
                self._populate_part_details(item)
                return
            self._set_status(f"Fetching verified specs and pinout for {mpn}...")

            def on_ok(part: Dict[str, Any]) -> None:
                self._populate_part_details(part)
                self._set_status(f"Loaded {mpn}.")

            def on_err(exc: Exception) -> None:
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_status(msg)

            self._run_async("fetch-part", lambda: self._api_client().get_part(mpn), on_ok, on_err)

        def _on_add_cloud_symbol(self, _event: Any) -> None:
            if not self._selected_part:
                return
            proj_dir = self._resolve_project_dir(prompt_if_missing=True)
            if proj_dir is None:
                return
            try:
                res = import_cloud_part(
                    self._selected_part,
                    proj_dir,
                    lib_name=self._config.default_lib_name,
                )
            except Exception as exc:  # noqa: BLE001
                wx.MessageBox(f"Import failed: {exc}", PLUGIN_NAME, wx.OK | wx.ICON_ERROR, parent=self)
                return
            self._cloud_import_result = res
            if res.symbol_ids and self._backend.supports_symbol_placement():
                self._place_cloud_sym_btn.Enable()
            else:
                self._place_cloud_sym_btn.Disable()
            if res.footprint_files and self._backend.supports_footprint_placement():
                self._place_cloud_fp_btn.Enable()
            else:
                self._place_cloud_fp_btn.Disable()
            self._set_status(f"Added {', '.join(res.symbol_ids)} to {res.sym_lib_path}.")
            wx.MessageBox(res.summary_text(), "Symbol Added to Project", wx.OK | wx.ICON_INFORMATION, parent=self)

        def _on_place_cloud_symbol(self, _event: Any) -> None:
            res = self._cloud_import_result
            if not res or not res.symbol_ids or not self._backend.supports_symbol_placement():
                return
            self._place_symbol_from_import(res, self._selected_part or {})

        def _on_place_cloud_footprint(self, _event: Any) -> None:
            res = self._cloud_import_result
            if not res or not res.footprint_files or not res.fp_lib_dir or not self._backend.supports_footprint_placement():
                return
            self._place_footprint_from_import(res, self._selected_part or {})

        # -- Tab 2: Parse Datasheet -------------------------------------------

        def _build_parse_tab(self, parent: wx.Window) -> wx.Panel:
            tab = wx.Panel(parent)
            tab.SetBackgroundColour(colour("canvas_bg"))
            sizer = wx.BoxSizer(wx.VERTICAL)

            # Clean white submit card (no cramped StaticBox!)
            card = wx.Panel(tab)
            card.SetBackgroundColour(colour("card_bg"))
            c_sizer = wx.BoxSizer(wx.VERTICAL)

            hdr_row = wx.BoxSizer(wx.HORIZONTAL)
            hdr_row.Add(
                make_section_label(card, "Submit Datasheet to Coppr Parser (481 Verification Checks)"),
                0,
                wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
                16,
            )
            self._mode_pdf = wx.RadioButton(card, label="Local PDF File", style=wx.RB_GROUP)
            self._mode_url = wx.RadioButton(card, label="Datasheet URL")
            self._mode_pdf.SetForegroundColour(colour("ink"))
            self._mode_url.SetForegroundColour(colour("ink"))
            self._mode_pdf.SetValue(True)
            self._mode_pdf.Bind(wx.EVT_RADIOBUTTON, self._on_parse_mode_change)
            self._mode_url.Bind(wx.EVT_RADIOBUTTON, self._on_parse_mode_change)
            hdr_row.AddStretchSpacer(1)
            hdr_row.Add(self._mode_pdf, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 14)
            hdr_row.Add(self._mode_url, 0, wx.ALIGN_CENTER_VERTICAL)
            c_sizer.Add(hdr_row, 0, wx.EXPAND | wx.ALL, 10)

            grid = wx.FlexGridSizer(cols=2, vgap=8, hgap=10)
            grid.AddGrowableCol(1, 1)

            lbl_src = wx.StaticText(card, label="PDF / URL:")
            lbl_src.SetForegroundColour(colour("ink"))
            grid.Add(lbl_src, 0, wx.ALIGN_CENTER_VERTICAL)
            src_row = wx.BoxSizer(wx.HORIZONTAL)
            self._parse_source_ctrl = wx.TextCtrl(card)
            self._parse_source_ctrl.SetFont(make_font(self._parse_source_ctrl.GetFont(), mono=True))
            self._parse_source_ctrl.SetHint("Select a local PDF datasheet (<= 40 MB)")
            self._browse_pdf_btn = wx.Button(card, label="Browse PDF...")
            self._browse_pdf_btn.Bind(wx.EVT_BUTTON, self._on_browse_pdf)
            src_row.Add(self._parse_source_ctrl, 1, wx.EXPAND | wx.RIGHT, 8)
            src_row.Add(self._browse_pdf_btn, 0)
            grid.Add(src_row, 1, wx.EXPAND)

            lbl_meta = wx.StaticText(card, label="MPN / Manufacturer:")
            lbl_meta.SetForegroundColour(colour("ink"))
            grid.Add(lbl_meta, 0, wx.ALIGN_CENTER_VERTICAL)
            meta_row = wx.BoxSizer(wx.HORIZONTAL)
            self._parse_mpn_ctrl = wx.TextCtrl(card)
            self._parse_mpn_ctrl.SetFont(make_font(self._parse_mpn_ctrl.GetFont(), mono=True))
            self._parse_mpn_ctrl.SetHint("MPN (required)")
            self._parse_mfr_ctrl = wx.TextCtrl(card)
            self._parse_mfr_ctrl.SetHint("Manufacturer (required)")
            self._parse_cat_ctrl = wx.ComboBox(card, choices=COMMON_CATEGORIES, style=wx.CB_DROPDOWN)
            self._parse_cat_ctrl.SetHint("Category (optional)")
            meta_row.Add(self._parse_mpn_ctrl, 1, wx.EXPAND | wx.RIGHT, 8)
            meta_row.Add(self._parse_mfr_ctrl, 1, wx.EXPAND | wx.RIGHT, 8)
            meta_row.Add(self._parse_cat_ctrl, 1, wx.EXPAND)
            grid.Add(meta_row, 1, wx.EXPAND)

            c_sizer.Add(grid, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            submit_row = wx.BoxSizer(wx.HORIZONTAL)
            self._submit_job_btn = style_primary_button(wx.Button(card, label="Parse with Coppr"))
            self._submit_job_btn.Bind(wx.EVT_BUTTON, self._on_submit_parse_job)
            self._refresh_jobs_btn = wx.Button(card, label="Refresh Recent Jobs")
            self._refresh_jobs_btn.Bind(wx.EVT_BUTTON, self._on_refresh_jobs)
            submit_row.Add(self._submit_job_btn, 0, wx.RIGHT, 8)
            submit_row.Add(self._refresh_jobs_btn, 0)
            c_sizer.Add(submit_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            card.SetSizer(c_sizer)
            sizer.Add(card, 0, wx.EXPAND | wx.ALL, 10)

            # Recent jobs table
            self._jobs_list = wx.ListCtrl(tab, style=wx.LC_REPORT | wx.LC_SINGLE_SEL, size=(-1, 140))
            for idx, (heading, width) in enumerate([
                ("Job ID", 118),
                ("MPN", 160),
                ("Manufacturer", 150),
                ("Status", 94),
                ("Step", 96),
                ("Pages", 60),
                ("Cost / Cache", 315),
            ]):
                self._jobs_list.InsertColumn(idx, heading, width=width)
            self._jobs_list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_select_job)
            sizer.Add(self._jobs_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            # Live progress strip & log drawer
            self._job_status_lbl = wx.StaticText(tab, label="Select a job or click 'Refresh Recent Jobs'.")
            self._job_status_lbl.SetForegroundColour(colour("ink"))
            self._job_status_lbl.SetFont(make_font(self._job_status_lbl.GetFont(), bold=True))
            self._job_gauge = wx.Gauge(tab, range=100, size=(-1, 14))
            self._job_events_txt = wx.TextCtrl(
                tab,
                style=wx.TE_MULTILINE | wx.TE_READONLY,
                size=(-1, 118),
            )
            style_readonly_drawer(self._job_events_txt, mono=True)
            sizer.Add(self._job_status_lbl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
            sizer.Add(self._job_gauge, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 7)
            sizer.Add(self._job_events_txt, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            # Action bar: Import/Place on left, Opt-in Split Inspector & Playground on right
            imp_row = wx.BoxSizer(wx.HORIZONTAL)
            self._import_export_btn = style_primary_button(
                wx.Button(tab, label="Import Symbol && Footprint to Project")
            )
            self._import_export_btn.Disable()
            self._import_export_btn.Bind(wx.EVT_BUTTON, self._on_import_job_export)

            self._place_job_sym_btn = wx.Button(tab, label="Place Imported Symbol")
            self._place_job_sym_btn.Disable()
            self._place_job_sym_btn.SetToolTip(
                "Place the imported schematic symbol directly onto the open KiCad 11 Schematic Editor sheet via IPC."
            )
            self._place_job_sym_btn.Bind(wx.EVT_BUTTON, self._on_place_job_symbol)

            self._place_job_fp_btn = wx.Button(tab, label="Place Imported Footprint")
            self._place_job_fp_btn.Disable()
            self._place_job_fp_btn.Bind(wx.EVT_BUTTON, self._on_place_job_footprint)

            self._inspect_job_btn = style_primary_button(
                wx.Button(tab, label="Inspect Datasheet && Verification...")
            )
            self._inspect_job_btn.Disable()
            self._inspect_job_btn.SetToolTip(
                "Open the optional split-pane Datasheet Page Viewer & 481-Check Verification Inspector."
            )
            self._inspect_job_btn.Bind(wx.EVT_BUTTON, self._on_open_datasheet_inspector)

            self._open_playground_btn = wx.Button(tab, label="Open in Playground")
            self._open_playground_btn.Disable()
            self._open_playground_btn.SetToolTip("Open this parse run in the Coppr Developer Console Playground.")
            self._open_playground_btn.Bind(wx.EVT_BUTTON, self._on_open_job_in_playground)

            imp_row.Add(self._import_export_btn, 0, wx.RIGHT, 8)
            imp_row.Add(self._place_job_sym_btn, 0, wx.RIGHT, 8)
            imp_row.Add(self._place_job_fp_btn, 0, wx.RIGHT, 8)
            imp_row.AddStretchSpacer(1)
            imp_row.Add(self._inspect_job_btn, 0, wx.RIGHT, 8)
            imp_row.Add(self._open_playground_btn, 0)
            sizer.Add(imp_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            tab.SetSizer(sizer)
            return tab

        def _populate_jobs_table(self, jobs: List[Dict[str, Any]]) -> None:
            self._jobs = list(jobs)
            self._jobs_list.DeleteAllItems()
            for job in self._jobs:
                cached = is_cached_job(job)
                status = str(job.get("status") or "")
                row = self._jobs_list.InsertItem(
                    self._jobs_list.GetItemCount(),
                    str(job.get("id") or "")[:12],
                )
                self._jobs_list.SetItem(row, 1, str(job.get("mpn") or ""))
                self._jobs_list.SetItem(row, 2, str(job.get("manufacturer") or ""))
                self._jobs_list.SetItem(row, 3, status)
                self._jobs_list.SetItem(row, 4, str(job.get("step") or "-"))
                self._jobs_list.SetItem(row, 5, str(job.get("pages") or "-"))
                self._jobs_list.SetItem(row, 6, format_job_cost_or_cache(job, job.get("cost"), verbose=True))
                tone = "teal" if cached else semantic_tone_for_status(status)
                style_list_row(self._jobs_list, row, tone=tone, bold=cached)

        def _on_parse_mode_change(self, _event: Any) -> None:
            is_pdf = self._mode_pdf.GetValue()
            self._browse_pdf_btn.Enable(is_pdf)
            self._parse_source_ctrl.SetHint(
                "Select a local PDF datasheet (<= 40 MB)" if is_pdf else "https://manufacturer.com/datasheet.pdf"
            )

        def _on_browse_pdf(self, _event: Any) -> None:
            with wx.FileDialog(
                self,
                "Choose Datasheet PDF",
                wildcard="PDF files (*.pdf)|*.pdf|All files (*.*)|*.*",
                style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
            ) as dlg:
                if dlg.ShowModal() == wx.ID_OK:
                    self._parse_source_ctrl.SetValue(dlg.GetPath())
                    if not self._parse_mpn_ctrl.GetValue().strip():
                        self._parse_mpn_ctrl.SetValue(Path(dlg.GetPath()).stem)

        def _on_submit_parse_job(self, _event: Any) -> None:
            src = self._parse_source_ctrl.GetValue().strip()
            mpn = self._parse_mpn_ctrl.GetValue().strip()
            mfr = self._parse_mfr_ctrl.GetValue().strip()
            cat = self._parse_cat_ctrl.GetValue().strip() or None
            is_pdf = self._mode_pdf.GetValue()

            if not src or not mpn or not mfr:
                wx.MessageBox(
                    "Provide a datasheet PDF/URL, MPN, and Manufacturer.",
                    PLUGIN_NAME,
                    wx.OK | wx.ICON_WARNING,
                    parent=self,
                )
                return

            self._submit_job_btn.Disable()
            self._set_status(f"Submitting {mpn} to Coppr Parser...")

            def task() -> Dict[str, Any]:
                client = self._api_client()
                if is_pdf:
                    return client.submit_job_pdf(pdf_path=Path(src), manufacturer=mfr, mpn=mpn, category=cat)
                return client.submit_job_url(datasheet_url=src, manufacturer=mfr, mpn=mpn, category=cat)

            def on_ok(accepted: Dict[str, Any]) -> None:
                self._submit_job_btn.Enable()
                jid = str(accepted.get("job_id") or "")
                self._selected_job_id = jid
                self._selected_job_live = None
                self._live_etag = None
                if is_cached_job(accepted):
                    src_lbl = format_cache_source(accepted.get("cache_source"))
                    self._set_status(f"Cache hit ($0.00 via {src_lbl}) — job {jid[:12]} ready immediately.")
                else:
                    self._set_status(f"Queued parse job {jid[:12]}...")
                self._inspect_job_btn.Enable(bool(jid))
                self._open_playground_btn.Enable(bool(jid))
                self._on_refresh_jobs(None)
                if jid:
                    self._poll_selected_job()
                    if not is_cached_job(accepted) and not self._poll_timer.IsRunning():
                        self._poll_timer.Start(5000)

            def on_err(exc: Exception) -> None:
                self._submit_job_btn.Enable()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_status(msg)
                wx.MessageBox(msg, "Datasheet Submission Failed", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async("submit-job", task, on_ok, on_err)

        def _on_refresh_jobs(self, _event: Any) -> None:
            self._refresh_jobs_btn.Disable()
            self._set_status("Loading recent parse jobs...")

            def on_ok(resp: Dict[str, Any]) -> None:
                self._refresh_jobs_btn.Enable()
                self._populate_jobs_table(list(resp.get("jobs") or []))
                self._set_status(f"Loaded {len(self._jobs)} recent parse job(s).")

            def on_err(exc: Exception) -> None:
                self._refresh_jobs_btn.Enable()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_status(msg)
                wx.MessageBox(msg, "Could Not List Jobs", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async("list-jobs", lambda: self._api_client().list_jobs(limit=50, include_cost=True), on_ok, on_err)

        def _on_select_job(self, event: Any) -> None:
            idx = event.GetIndex()
            if idx < 0 or idx >= len(self._jobs):
                return
            job = self._jobs[idx]
            self._selected_job_id = str(job.get("id") or "")
            self._selected_job = job
            self._selected_job_live = None
            self._live_etag = None
            self._job_import_result = None
            self._place_job_sym_btn.Disable()
            self._place_job_fp_btn.Disable()
            self._inspect_job_btn.Enable(bool(self._selected_job_id))
            self._open_playground_btn.Enable(bool(self._selected_job_id))
            self._poll_selected_job()

        def _on_poll_timer(self, _event: Any) -> None:
            if not self._selected_job_id:
                self._poll_timer.Stop()
                return
            if self._selected_job and self._selected_job.get("status") in ("succeeded", "failed"):
                self._poll_timer.Stop()
                return
            self._poll_selected_job()

        def _poll_selected_job(self) -> None:
            jid = self._selected_job_id
            if not jid:
                return

            def task() -> Dict[str, Any]:
                client = self._api_client()
                job = client.get_job(jid, include_cost=True)
                cost_data = job.get("cost")
                if cost_data is None and not is_cached_job(job):
                    try:
                        cost_resp = client.get_job_cost(jid)
                        cost_data = cost_resp.get("cost")
                    except CopprApiError:
                        cost_data = None
                live_payload = None
                new_etag = self._live_etag
                try:
                    new_etag, live_payload = client.get_job_live(jid, etag=self._live_etag)
                except CopprApiError:
                    pass
                return {"job": job, "cost": cost_data, "etag": new_etag, "live": live_payload}

            def on_ok(bundle: Dict[str, Any]) -> None:
                job = bundle["job"]
                if str(job.get("id") or "") != self._selected_job_id:
                    return
                self._selected_job = job
                if isinstance(bundle.get("live"), dict):
                    self._selected_job_live = bundle["live"]
                self._live_etag = bundle.get("etag")
                pct, status_line = format_job_progress(job)
                cost_line = format_job_cost_or_cache(job, bundle.get("cost"), verbose=True)
                if is_cached_job(job):
                    self._job_status_lbl.SetForegroundColour(colour("teal_fg"))
                    self._job_status_lbl.SetLabel(escape_wx_label(status_line))
                else:
                    st = str(job.get("status") or "")
                    tone = semantic_tone_for_status(st)
                    self._job_status_lbl.SetForegroundColour(
                        colour("green_fg") if tone == "green" else (
                            colour("crimson_fg") if tone == "crimson" else (
                                colour("bronze_fg") if tone == "bronze" else colour("ink")
                            )
                        )
                    )
                    self._job_status_lbl.SetLabel(escape_wx_label(f"{status_line}  |  Cost: {cost_line}"))
                self._job_gauge.SetValue(pct)

                lines: List[str] = []
                if is_cached_job(job):
                    src_lbl = format_cache_source(job.get("cache_source"))
                    lines.append(f"Cache hit: resolved instantaneously ($0.00) from {src_lbl}.")
                steps_done = [s.get("step") for s in (job.get("completed_steps") or []) if isinstance(s, dict)]
                if steps_done:
                    lines.append("Completed layers: " + " -> ".join(str(s) for s in steps_done))
                live = self._selected_job_live
                if isinstance(live, dict):
                    ver = live.get("verification") if isinstance(live.get("verification"), dict) else {}
                    summary = ver.get("counts") or ver.get("summary") or {}
                    if isinstance(summary, dict) and summary:
                        lines.append(
                            f"Verification: verified={summary.get('verified', 0)}, "
                            f"needs_review={summary.get('needs_review', 0)}, "
                            f"withheld={summary.get('withheld', 0)}"
                        )
                    specs = live.get("specs") or []
                    pins = live.get("pins") or []
                    if specs or pins:
                        lines.append(f"Extracted items so far: {len(specs)} spec(s), {len(pins)} pin(s)")
                for ev in (job.get("events") or [])[-8:]:
                    if isinstance(ev, dict):
                        lines.append(f"[{ev.get('step', '')}] {ev.get('text', '')}")
                if lines:
                    self._job_events_txt.SetValue("\n".join(lines))

                status = str(job.get("status") or "")
                self._import_export_btn.Enable(status == "succeeded")
                self._inspect_job_btn.Enable(bool(self._selected_job_id))
                self._open_playground_btn.Enable(bool(self._selected_job_id))
                if status in ("queued", "running"):
                    if not self._poll_timer.IsRunning():
                        self._poll_timer.Start(5000)
                elif self._poll_timer.IsRunning():
                    self._poll_timer.Stop()

            def on_err(exc: Exception) -> None:
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_status(msg)

            self._run_async("poll-job", task, on_ok, on_err)

        def _on_open_datasheet_inspector(self, _event: Any) -> None:
            jid = self._selected_job_id
            if not jid:
                return
            with DatasheetInspectorDialog(
                self,
                api_client_factory=self._api_client,
                job_id=jid,
                job_meta=self._selected_job,
                initial_live=self._selected_job_live,
                on_import_requested=(
                    (lambda: self._on_import_job_export(None))
                    if (self._selected_job or {}).get("status") == "succeeded"
                    else None
                ),
            ) as inspector:
                inspector.ShowModal()

        def _on_open_job_in_playground(self, _event: Any) -> None:
            jid = self._selected_job_id
            if not jid:
                return
            webbrowser.open(playground_run_url(jid))

        def _on_import_job_export(self, _event: Any) -> None:
            jid = self._selected_job_id
            if not jid:
                return
            proj_dir = self._resolve_project_dir(prompt_if_missing=True)
            if proj_dir is None:
                return
            self._import_export_btn.Disable()
            self._set_status(f"Downloading export zip for job {jid[:12]}...")

            job_meta = self._selected_job or {}

            def task() -> ImportResult:
                zip_bytes = self._api_client().download_job_export(jid)
                return import_export_zip(
                    zip_bytes,
                    proj_dir,
                    lib_name=self._config.default_lib_name,
                    fallback_mpn=str(job_meta.get("mpn") or ""),
                    fallback_manufacturer=str(job_meta.get("manufacturer") or ""),
                )

            def on_ok(res: ImportResult) -> None:
                self._import_export_btn.Enable()
                self._job_import_result = res
                can_place_sym = bool(res.symbol_ids and self._backend.supports_symbol_placement())
                can_place_fp = bool(
                    res.footprint_files and res.fp_lib_dir and self._backend.supports_footprint_placement()
                )
                self._place_job_sym_btn.Enable(can_place_sym)
                self._place_job_fp_btn.Enable(can_place_fp)
                self._set_status(f"Imported {res.mpn} into {proj_dir}.")
                wx.MessageBox(res.summary_text(), "Export Imported", wx.OK | wx.ICON_INFORMATION, parent=self)

            def on_err(exc: Exception) -> None:
                self._import_export_btn.Enable()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_status(msg)
                wx.MessageBox(msg, "Export Import Failed", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async("import-export", task, on_ok, on_err)

        def _on_place_job_symbol(self, _event: Any) -> None:
            res = self._job_import_result
            if not res or not res.symbol_ids or not self._backend.supports_symbol_placement():
                return
            self._place_symbol_from_import(res, self._selected_job or {})

        def _on_place_job_footprint(self, _event: Any) -> None:
            res = self._job_import_result
            if not res or not res.footprint_files or not res.fp_lib_dir or not self._backend.supports_footprint_placement():
                return
            self._place_footprint_from_import(res, self._selected_job or {})

        def _place_symbol_from_import(self, res: ImportResult, part_meta: Dict[str, Any]) -> None:
            if not res.symbol_ids:
                return
            first_sym = res.symbol_ids[0]
            if ":" in first_sym:
                lib_nick, _, sym_name = first_sym.partition(":")
            else:
                lib_nick, sym_name = res.lib_name, first_sym
            prefix = infer_reference_prefix(part_meta)
            try:
                placed = self._backend.place_symbol(
                    lib_nick,
                    sym_name,
                    sym_lib_path=res.sym_lib_path,
                    ref_prefix=prefix,
                    value=res.mpn,
                )
            except Exception as exc:  # noqa: BLE001
                wx.MessageBox(f"Could not place symbol: {exc}", PLUGIN_NAME, wx.OK | wx.ICON_ERROR, parent=self)
                return
            x_mm, y_mm = placed["position_mm"]
            self._set_status(
                f"Placed {placed['reference']} ({placed['symbol']}) on Schematic at ({x_mm:.2f}, {y_mm:.2f}) mm."
            )

        def _place_footprint_from_import(self, res: ImportResult, part_meta: Dict[str, Any]) -> None:
            if not res.fp_lib_dir or not res.footprint_files:
                return
            fp_stem = res.footprint_files[0].stem
            prefix = infer_reference_prefix(part_meta)
            try:
                placed = self._backend.load_and_place_footprint(
                    res.fp_lib_dir,
                    fp_stem,
                    lib_name=res.lib_name,
                    ref_prefix=prefix,
                    value=res.mpn,
                )
            except Exception as exc:  # noqa: BLE001
                wx.MessageBox(f"Could not place footprint: {exc}", PLUGIN_NAME, wx.OK | wx.ICON_ERROR, parent=self)
                return
            x_mm, y_mm = placed["position_mm"]
            self._set_status(
                f"Placed {placed['reference']} ({placed['footprint']}) at ({x_mm:.2f}, {y_mm:.2f}) mm."
            )

        # -- Tab 3: Pre-Fab Triage (Cloud PCB Review & Local CLI) -------------

        def _build_triage_tab(self, parent: wx.Window) -> wx.Panel:
            tab = wx.Panel(parent)
            tab.SetBackgroundColour(colour("canvas_bg"))
            sizer = wx.BoxSizer(wx.VERTICAL)

            # White review mode & progress card
            top_card = wx.Panel(tab)
            top_card.SetBackgroundColour(colour("card_bg"))
            tc_sizer = wx.BoxSizer(wx.VERTICAL)

            top_row = wx.BoxSizer(wx.HORIZONTAL)
            mode_lbl = wx.StaticText(top_card, label="Review Mode:")
            mode_lbl.SetForegroundColour(colour("ink"))
            mode_lbl.SetFont(make_font(mode_lbl.GetFont(), bold=True))
            top_row.Add(mode_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            self._review_mode_choice = wx.Choice(top_card, choices=REVIEW_MODE_CHOICES)
            self._review_mode_choice.SetSelection(0)
            self._review_mode_choice.Bind(wx.EVT_CHOICE, lambda _e: self._refresh_cli_status())
            self._run_triage_btn = style_primary_button(wx.Button(top_card, label="Run Pre-Fab Triage"))
            self._run_triage_btn.Bind(wx.EVT_BUTTON, self._on_run_triage)
            self._open_triage_btn = wx.Button(top_card, label="Open Triage JSON...")
            self._open_triage_btn.Bind(wx.EVT_BUTTON, self._on_open_triage_json)
            top_row.Add(self._review_mode_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
            top_row.Add(self._run_triage_btn, 0, wx.RIGHT, 8)
            top_row.Add(self._open_triage_btn, 0)
            tc_sizer.Add(top_row, 0, wx.EXPAND | wx.ALL, 10)

            # Mode/CLI status & live Cloud Review progress bar
            self._cli_status_lbl = wx.StaticText(top_card, label="")
            self._cli_status_lbl.SetForegroundColour(colour("ink"))
            self._cli_status_lbl.SetFont(make_font(self._cli_status_lbl.GetFont(), mono=True, delta=-1))
            self._review_gauge = wx.Gauge(top_card, range=100, size=(-1, 13))
            tc_sizer.Add(self._cli_status_lbl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
            tc_sizer.Add(self._review_gauge, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            top_card.SetSizer(tc_sizer)
            sizer.Add(top_card, 0, wx.EXPAND | wx.ALL, 10)

            # Tier filters
            filt_row = wx.BoxSizer(wx.HORIZONTAL)
            self._tier_cbs: Dict[int, wx.CheckBox] = {}
            for tier_num, label, tone_key in (
                (1, "Tier 1: Board-killers", "crimson_fg"),
                (2, "Tier 2: High-risk", "bronze_fg"),
                (3, "Tier 3: Advisories", "ink"),
                (4, "Tier 4: Info / Not verified", "muted"),
            ):
                cb = wx.CheckBox(tab, label=label)
                cb.SetValue(True)
                cb.SetForegroundColour(colour(tone_key))
                cb.SetFont(make_font(cb.GetFont(), bold=(tier_num in (1, 2))))
                cb.Bind(wx.EVT_CHECKBOX, lambda _e: self._render_triage_table())
                self._tier_cbs[tier_num] = cb
                filt_row.Add(cb, 0, wx.RIGHT, 14)
            sizer.Add(filt_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            # Semantic Verdict Summary Banner
            self._verdict_card = wx.Panel(tab)
            self._verdict_card.SetBackgroundColour(colour("card_bg"))
            vc_row = wx.BoxSizer(wx.HORIZONTAL)
            self._verdict_accent = wx.Panel(self._verdict_card, size=(4, -1))
            self._verdict_accent.SetBackgroundColour(colour("copper_accent"))
            vc_row.Add(self._verdict_accent, 0, wx.EXPAND | wx.RIGHT, 10)
            self._triage_summary_lbl = wx.StaticText(
                self._verdict_card,
                label="Run Cloud PCB Review (no local CLI required) or Local CLI Pre-Fab Triage on your active KiCad project.",
            )
            self._triage_summary_lbl.SetForegroundColour(colour("ink"))
            self._triage_summary_lbl.SetFont(make_font(self._triage_summary_lbl.GetFont(), bold=True))
            vc_row.Add(self._triage_summary_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.TOP | wx.BOTTOM | wx.RIGHT, 7)
            self._verdict_card.SetSizer(vc_row)
            sizer.Add(self._verdict_card, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            # Findings list
            self._triage_list = wx.ListCtrl(tab, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
            for idx, (heading, width) in enumerate([
                ("Tier", 68),
                ("Code", 225),
                ("RefDes", 104),
                ("Count", 54),
                ("Finding", 335),
                ("Source", 230),
            ]):
                self._triage_list.InsertColumn(idx, heading, width=width)
            self._triage_list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_select_triage_finding)
            self._triage_list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._on_focus_selected_refdes)
            sizer.Add(self._triage_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            # Detail box (monospace, generous height so coordinates, measured/limit, fix & refs all show cleanly)
            self._triage_detail_txt = wx.TextCtrl(
                tab,
                style=wx.TE_MULTILINE | wx.TE_READONLY,
                size=(-1, 155),
            )
            style_readonly_drawer(self._triage_detail_txt, mono=True)
            sizer.Add(self._triage_detail_txt, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            # Focus & Hosted Coppr Page button row
            focus_row = wx.BoxSizer(wx.HORIZONTAL)
            self._focus_ref_btn = style_primary_button(wx.Button(tab, label=self._backend.focus_button_label()))
            self._focus_ref_btn.Disable()
            self._focus_ref_btn.Bind(wx.EVT_BUTTON, self._on_focus_selected_refdes)
            self._open_hosted_btn = style_primary_button(wx.Button(tab, label="Open Hosted Coppr Page"))
            self._open_hosted_btn.Disable()
            self._open_hosted_btn.SetToolTip("Opens the interactive hosted Coppr Page report in your browser when available.")
            self._open_hosted_btn.Bind(wx.EVT_BUTTON, self._on_open_hosted_page)
            install_btn = wx.Button(tab, label="Get Coppr CLI (copprlab.com)")
            install_btn.Bind(wx.EVT_BUTTON, lambda _e: webbrowser.open(WEBSITE_URL))
            focus_row.Add(self._focus_ref_btn, 0, wx.RIGHT, 8)
            focus_row.Add(self._open_hosted_btn, 0, wx.RIGHT, 8)
            focus_row.AddStretchSpacer(1)
            focus_row.Add(install_btn, 0)
            sizer.Add(focus_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            tab.SetSizer(sizer)
            return tab

        def _select_default_review_mode(self) -> None:
            if self._has_cloud_credential():
                self._review_mode_choice.SetSelection(0)  # Coppr Cloud (Full)
            elif discover_copper_cli(self._config.copper_cli_path) is not None:
                self._review_mode_choice.SetSelection(2)  # Local CLI (Offline)
            else:
                self._review_mode_choice.SetSelection(0)  # Coppr Cloud (Full)
            self._refresh_cli_status()

        def _selected_review_mode(self) -> str:
            sel = self._review_mode_choice.GetSelection()
            if sel == 0:
                return "cloud_full"
            if sel == 1:
                return "cloud_deterministic"
            return "local_cli"

        def _refresh_cli_status(self) -> None:
            mode = self._selected_review_mode()
            if mode in ("cloud_full", "cloud_deterministic"):
                label = "Full AI + Deterministic" if mode == "cloud_full" else "Fast Deterministic"
                if self._has_cloud_credential():
                    self._cli_status_lbl.SetForegroundColour(colour("green_fg"))
                    self._cli_status_lbl.SetLabel(
                        escape_wx_label(f"Coppr Cloud PCB Review ({label}) ready — no local CLI required.")
                    )
                else:
                    self._cli_status_lbl.SetForegroundColour(colour("bronze_fg"))
                    self._cli_status_lbl.SetLabel(
                        "Coppr Cloud PCB Review needs a Coppr sign-in or an API key — see Settings..."
                    )
                return
            cli = discover_copper_cli(self._config.copper_cli_path)
            if cli is not None:
                self._cli_status_lbl.SetForegroundColour(colour("green_fg"))
                self._cli_status_lbl.SetLabel(escape_wx_label(f"Local Coppr CLI: {cli}"))
            else:
                self._cli_status_lbl.SetForegroundColour(colour("bronze_fg"))
                self._cli_status_lbl.SetLabel(
                    "Local Coppr CLI not found on PATH (switch to Coppr Cloud mode or install at copprlab.com)"
                )

        def _display_triage_report(self, report: TriageReport) -> None:
            self._triage_report = report
            self._triage_summary_lbl.SetLabel(escape_wx_label(f"{report.project}  —  {report.summary}"))
            v = str(report.verdict or "").strip().lower()
            if v == "ship":
                bg, fg, acc = "green_bg", "green_fg", "green_fg"
            elif v == "do_not_fab":
                bg, fg, acc = "crimson_bg", "crimson_fg", "crimson_fg"
            elif v == "fix_before_fab" or report.tier_counts.get(1, 0) > 0:
                bg, fg, acc = "bronze_bg", "bronze_fg", "bronze_fg"
            else:
                bg, fg, acc = "card_bg", "ink", "copper_accent"
            self._verdict_card.SetBackgroundColour(colour(bg))
            self._triage_summary_lbl.SetBackgroundColour(colour(bg))
            self._triage_summary_lbl.SetForegroundColour(colour(fg))
            self._verdict_accent.SetBackgroundColour(colour(acc))
            self._verdict_card.Refresh()

            self._open_hosted_btn.Enable(bool(report.hosted_report_url))
            self._render_triage_table()

        def _render_triage_table(self) -> None:
            self._triage_list.DeleteAllItems()
            self._visible_findings = []
            self._focus_ref_btn.Disable()
            if not self._triage_report:
                return
            for finding in self._triage_report.findings:
                cb = self._tier_cbs.get(finding.tier)
                if cb is not None and not cb.GetValue():
                    continue
                self._visible_findings.append(finding)
                row = self._triage_list.InsertItem(
                    self._triage_list.GetItemCount(),
                    f"Tier {finding.tier}",
                )
                self._triage_list.SetItem(row, 1, finding.code)
                self._triage_list.SetItem(row, 2, ", ".join(finding.refdes[:4]))
                self._triage_list.SetItem(row, 3, str(finding.count))
                self._triage_list.SetItem(row, 4, finding.title)
                self._triage_list.SetItem(row, 5, finding.source)
                tone = (
                    "crimson" if finding.tier == 1 else (
                        "bronze" if finding.tier == 2 else (
                            "muted" if finding.tier >= 4 else "neutral"
                        )
                    )
                )
                style_list_row(self._triage_list, row, tone=tone, bold=(finding.tier == 1))

        def _selected_finding(self) -> Optional[TriageFinding]:
            idx = self._triage_list.GetFirstSelected()
            if idx < 0 or idx >= len(self._visible_findings):
                return None
            return self._visible_findings[idx]

        def _focus_target_mode(self) -> str:
            if self._backend.has_active_pcb() and self._backend.has_active_schematic():
                return "both"
            return "auto"

        def _focus_status_suffix(self) -> str:
            has_pcb = self._backend.has_active_pcb()
            has_sch = self._backend.has_active_schematic()
            if has_pcb and has_sch:
                return "KiCad (Schematic & PCB)"
            if has_sch:
                return "Schematic Editor"
            return "PCB Editor"

        def _on_select_triage_finding(self, _event: Any) -> None:
            finding = self._selected_finding()
            if finding is None:
                self._focus_ref_btn.Disable()
                return
            self._triage_detail_txt.SetValue(format_finding_details(finding))
            self._triage_detail_txt.ShowPosition(0)
            has_doc = self._backend.has_active_document()
            self._focus_ref_btn.Enable(bool(finding.refdes and has_doc))

            # Clicking a finding with a refdes highlights it immediately when a document is open
            if finding.refdes and has_doc:
                target_mode = self._focus_target_mode()
                for ref in finding.refdes:
                    if self._backend.focus_reference(ref, target=target_mode):
                        self._set_status(f"Focused {ref} in {self._focus_status_suffix()}.")
                        break

        def _on_focus_selected_refdes(self, _event: Any) -> None:
            finding = self._selected_finding()
            if finding is None or not finding.refdes or not self._backend.has_active_document():
                return
            target_mode = self._focus_target_mode()
            for ref in finding.refdes:
                if self._backend.focus_reference(ref, target=target_mode):
                    self._set_status(f"Focused {ref} in {self._focus_status_suffix()}.")
                    return
            self._set_status(f"None of {', '.join(finding.refdes)} found in the open KiCad document.")

        def _on_open_hosted_page(self, _event: Any) -> None:
            if self._triage_report and self._triage_report.hosted_report_url:
                webbrowser.open(self._triage_report.hosted_report_url)

        def _on_run_triage(self, _event: Any) -> None:
            proj_dir = self._resolve_project_dir(prompt_if_missing=True)
            if proj_dir is None:
                return
            mode = self._selected_review_mode()
            if mode in ("cloud_full", "cloud_deterministic") and not self._has_cloud_credential():
                wx.MessageBox(
                    f"Sign in with Coppr or add an API key in Settings... to run Cloud PCB Reviews ({CONSOLE_URL}).",
                    PLUGIN_NAME,
                    wx.OK | wx.ICON_INFORMATION,
                    parent=self,
                )
                return

            active_board_path = self._backend.get_active_board_path()
            board_dirty = self._backend.is_board_modified()
            boards = discover_project_boards(proj_dir, active_board=active_board_path)
            if not boards:
                wx.MessageBox(
                    f"No .kicad_pcb file found in {proj_dir}. Open a KiCad PCB project before running a review.",
                    PLUGIN_NAME,
                    wx.OK | wx.ICON_WARNING,
                    parent=self,
                )
                return

            with PreReviewConfirmDialog(
                self,
                project_dir=proj_dir,
                boards=boards,
                active_board_path=active_board_path,
                board_is_dirty=board_dirty,
                review_mode=mode,
            ) as confirm_dlg:
                if confirm_dlg.ShowModal() != wx.ID_OK:
                    return
                selection = confirm_dlg.get_selection()

            if selection["save_board_first"]:
                ok, detail = self._backend.save_active_board()
                if not ok:
                    wx.MessageBox(
                        f"Review cancelled because the open board could not be saved:\n\n{detail}",
                        "Could Not Save PCB",
                        wx.OK | wx.ICON_ERROR,
                        parent=self,
                    )
                    return
                self._set_status(f"Saved active PCB ({Path(detail).name}). Starting review...")

            target_pcb: Path = selection["target_pcb"]
            selected_bom: Optional[Path] = selection["selected_bom"]
            include_boms: bool = bool(selection["include_boms"])

            if mode in ("cloud_full", "cloud_deterministic"):
                self._start_cloud_review(
                    proj_dir,
                    api_mode="full" if mode == "cloud_full" else "deterministic",
                    target_pcb=target_pcb,
                    selected_bom=selected_bom,
                    include_boms=include_boms,
                )
                return

            self._run_triage_btn.Disable()
            self._review_gauge.SetValue(0)
            self._set_status(f"Running local Coppr CLI Pre-Fab Triage on {target_pcb.name}...")

            cli_cfg = self._config.copper_cli_path

            def on_ok(res: Any) -> None:
                self._run_triage_btn.Enable()
                if not res.available:
                    self._set_status("Local Coppr CLI not installed.")
                    wx.MessageBox(res.install_hint, "Coppr CLI Not Found", wx.OK | wx.ICON_INFORMATION, parent=self)
                    return
                if res.error:
                    self._set_status(res.error)
                    wx.MessageBox(res.error, "Pre-Fab Triage Error", wx.OK | wx.ICON_ERROR, parent=self)
                    return
                if res.report is not None:
                    self._review_gauge.SetValue(100)
                    self._display_triage_report(res.report)
                    self._set_status(f"Pre-Fab Triage complete: {res.report.summary}")

            def on_err(exc: Exception) -> None:
                self._run_triage_btn.Enable()
                self._set_status(str(exc))
                wx.MessageBox(str(exc), "Pre-Fab Triage Error", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async(
                "prefab-triage",
                lambda: run_prefab_triage(proj_dir, configured_cli=cli_cfg, target_pcb=target_pcb),
                on_ok,
                on_err,
            )

        def _start_cloud_review(
            self,
            proj_dir: Path,
            *,
            api_mode: str,
            target_pcb: Optional[Path] = None,
            selected_bom: Optional[Path] = None,
            include_boms: bool = True,
        ) -> None:
            if not self._has_cloud_credential():
                wx.MessageBox(
                    f"Sign in with Coppr or add an API key in Settings... to run Cloud PCB Reviews ({CONSOLE_URL}).",
                    PLUGIN_NAME,
                    wx.OK | wx.ICON_INFORMATION,
                    parent=self,
                )
                return

            if self._review_poll_timer.IsRunning():
                self._review_poll_timer.Stop()
            self._active_review_id = None
            self._run_triage_btn.Disable()
            self._open_hosted_btn.Disable()
            self._review_gauge.SetValue(5)
            board_label = target_pcb.name if target_pcb is not None else proj_dir.name
            self._cli_status_lbl.SetForegroundColour(colour("bronze_fg"))
            self._cli_status_lbl.SetLabel(
                escape_wx_label(f"Packaging {board_label} and uploading to Coppr Cloud...")
            )
            self._set_status(f"Uploading {board_label} for Coppr Cloud Review ({api_mode})...")

            def task() -> Dict[str, Any]:
                zip_path, zip_summary = zip_kicad_project(
                    proj_dir,
                    target_pcb=target_pcb,
                    selected_bom=selected_bom,
                    include_boms=include_boms,
                )
                try:
                    accepted = self._api_client().submit_review(
                        zip_path,
                        mode=api_mode,
                        title=zip_summary.get("board_name") or proj_dir.name,
                        include_hosted_page=True,
                        share_mode="private_token",
                    )
                finally:
                    zip_path.unlink(missing_ok=True)
                return {"accepted": accepted, "zip_summary": zip_summary}

            def on_ok(payload: Dict[str, Any]) -> None:
                accepted = payload["accepted"]
                zip_summary = payload["zip_summary"]
                rid = str(accepted.get("review_id") or "")
                self._active_review_id = rid
                self._review_gauge.SetValue(10)
                self._cli_status_lbl.SetLabel(
                    escape_wx_label(f"Review {rid[:16]} queued ({zip_summary['file_count']} files uploaded)...")
                )
                self._set_status(f"Cloud PCB Review queued ({rid}). Polling progress...")
                if rid:
                    self._poll_active_review()
                    if not self._review_poll_timer.IsRunning():
                        self._review_poll_timer.Start(2500)
                else:
                    self._run_triage_btn.Enable()

            def on_err(exc: Exception) -> None:
                self._run_triage_btn.Enable()
                self._review_gauge.SetValue(0)
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._cli_status_lbl.SetForegroundColour(colour("crimson_fg"))
                self._cli_status_lbl.SetLabel(escape_wx_label(msg))
                self._set_status(msg)
                wx.MessageBox(msg, "Cloud PCB Review Failed", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async("submit-review", task, on_ok, on_err)

        def _on_review_poll_timer(self, _event: Any) -> None:
            if not self._active_review_id:
                self._review_poll_timer.Stop()
                return
            self._poll_active_review()

        def _poll_active_review(self) -> None:
            rid = self._active_review_id
            if not rid:
                return

            def task() -> Dict[str, Any]:
                client = self._api_client()
                status_obj = client.get_review(rid)
                result_obj = None
                if str(status_obj.get("status") or "") == "succeeded":
                    result_obj = client.get_review_result(rid)
                return {"status": status_obj, "result": result_obj}

            def on_ok(bundle: Dict[str, Any]) -> None:
                if rid != self._active_review_id:
                    return
                st = bundle["status"]
                pct, line = format_review_progress(st)
                self._review_gauge.SetValue(pct)
                state = str(st.get("status") or "")
                self._cli_status_lbl.SetForegroundColour(
                    colour("green_fg") if state == "succeeded" else (
                        colour("crimson_fg") if state == "failed" else colour("bronze_fg")
                    )
                )
                self._cli_status_lbl.SetLabel(escape_wx_label(line))

                if state == "succeeded" and isinstance(bundle.get("result"), dict):
                    if self._review_poll_timer.IsRunning():
                        self._review_poll_timer.Stop()
                    self._run_triage_btn.Enable()
                    report = parse_pcb_review_api_result_json(bundle["result"])
                    self._display_triage_report(report)
                    self._set_status(f"Cloud PCB Review complete: {report.summary}")
                elif state == "failed":
                    if self._review_poll_timer.IsRunning():
                        self._review_poll_timer.Stop()
                    self._run_triage_btn.Enable()
                    err = str(st.get("error") or "Cloud PCB Review failed.")
                    self._set_status(err)
                    wx.MessageBox(err, "Cloud PCB Review Failed", wx.OK | wx.ICON_ERROR, parent=self)

            def on_err(exc: Exception) -> None:
                if self._review_poll_timer.IsRunning():
                    self._review_poll_timer.Stop()
                self._run_triage_btn.Enable()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._cli_status_lbl.SetForegroundColour(colour("crimson_fg"))
                self._cli_status_lbl.SetLabel(escape_wx_label(msg))
                self._set_status(msg)

            self._run_async("poll-review", task, on_ok, on_err)

        def _on_open_triage_json(self, _event: Any) -> None:
            with wx.FileDialog(
                self,
                "Open Coppr Pre-Fab Triage or Cloud Review JSON",
                wildcard="JSON files (*.json)|*.json|All files (*.*)|*.*",
                style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
            ) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return
                path = Path(dlg.GetPath())
            try:
                report = load_triage_file(path)
            except Exception as exc:  # noqa: BLE001
                wx.MessageBox(f"Could not read triage file: {exc}", PLUGIN_NAME, wx.OK | wx.ICON_ERROR, parent=self)
                return
            self._display_triage_report(report)
            self._set_status(f"Loaded {path.name}: {report.summary}")

        # -- Settings ---------------------------------------------------------

        def _on_open_settings(self, _event: Any) -> None:
            with SettingsDialog(self, self._config, self._config_path) as dlg:
                result = dlg.ShowModal()
                if result != wx.ID_OK:
                    # a sign-in or sign-out in Settings takes effect at once, even when the dialog is cancelled
                    self._refresh_header_status()
                    self._refresh_cli_status()
                if result == wx.ID_OK:
                    had_key = self._has_cloud_credential()
                    self._config = dlg.updated_config
                    try:
                        save_config(self._config, self._config_path)
                    except OSError as exc:
                        wx.MessageBox(
                            f"Could not save settings: {exc}",
                            PLUGIN_NAME,
                            wx.OK | wx.ICON_ERROR,
                            parent=self,
                        )
                        return
                    self._refresh_header_status()
                    if not had_key and self._has_cloud_credential():
                        self._select_default_review_mode()
                    else:
                        self._refresh_cli_status()
                    self._set_status("Settings saved.")
else:  # pragma: no cover - exercised outside KiCad
    SettingsDialog = None  # type: ignore[assignment]
    PreReviewConfirmDialog = None  # type: ignore[assignment]
    CopprMainDialog = None  # type: ignore[assignment]
