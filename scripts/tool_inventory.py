"""Generate the review inventory from the live v2 catalog and the frozen v1 fixture."""

import json
from pathlib import Path

from src.dga.app import App
from src.dga.demo import sample
from src.dga.simulation import Scripted, SimDiscord

ROOT = Path(__file__).resolve().parents[1]

NOTES = {
    "send_message": "Only the originating publication scope; no mentions by default.",
    "reply_message": "One origin channel and a stable nonce. No fallback send after uncertainty.",
    "send_dm": "Opt-in /ask notification only; no model-selected recipient.",
    "read_image": "Attachment metadata only; no signed URLs.",
    "analyze_image": "Optional media extra + vision role, source attachment IDs only.",
    "create_emoji": "Only an approved attachment ID, validated 128×128 PNG/JPEG. No arbitrary URL.",
    "create_webhook": "Credential and URL never returned.",
    "create_invite": "Finite use count and TTL; no invitation secret returned.",
    "delete_invite": "Uses an opaque management reference for an invite created by this bot.",
    "switch_subscription_channel": "Temporary public focus only; no audience mixing.",
    "store_memory": "Scoped source refs required. Never a protected policy.",
    "delete_memory": "Note reference instead of guild/category key.",
    "start_council": "One bounded independent ballot per configured voter; no public debate.",
    "edit_role_position": "Only within a contiguous band of delegated cosmetic roles.",
    "set_channel_permissions": "Only bounded additional posting restrictions. Never grant access.",
    "create_role": "Cosmetic, zero permissions. No arbitrary grants.",
    "edit_role": "Cosmetic name/color only.",
    "assign_role": "Operator-listed cosmetic roles only. Management grants go through cases.",
    "remove_role": "Cosmetic only; case-managed roles require an attributable grant.",
    "add_roles_bulk": "One receipt per member, bounded by mutation budget.",
    "bulk_delete_messages": "Per-message verification; never repeat verified siblings.",
    "prune_members_preview": "Read only; not authorization to execute a prune.",
    "create_automod_rule": "Keyword block rules only.",
    "edit_automod_rule": "Bot-owned keyword rules only.",
    "create_scheduled_event": "External event with explicit start, end and location.",
    "edit_guild": "Name only, with explicit destructive delegation and a plan.",
    "ban_member": "No deletion of message history.",
    "get_audit_log": "IDs and action types only, private operations scope.",
    "edit_channel": "Allowlisted target; type-aware NSFW and forum tags; no implicit tag removal.",
    "create_channel": "Read-back includes the requested age restriction.",
    "create_forum_channel": "Read-back includes age restriction and tag names.",
}


def inventory():
    app = App(sample(ROOT), SimDiscord(), Scripted())
    old = json.loads((ROOT / "tests/fixtures/v1_tools.json").read_text(encoding="utf8"))
    catalog = app.catalog.tools
    rows = [
        "# Tool inventory · DGA v2",
        "",
        "Generated with `python -m scripts.tool_inventory`. This is a schema/handler inventory,",
        "**not** a claim of live compatibility. No live guild was accessed.",
        "",
        f"- v1: {len(old)} active names. v2: {len(catalog)} total registered operations.",
        f"- {len(set(old) & catalog.keys())} v1 names retained with scoped contracts; "
        f"{len(catalog.keys() - old.keys())} additions. Old signatures are not drop-in compatible.",
        "- `prune_members` is intentionally retired. Its count-based interface cannot guarantee a",
        "  fixed set of authorized targets. Use `prune_members_preview`; targeted moderation",
        "  has separate permissions, identity checks, a plan and per-target verification.",
        "- Group labels are for discovery. Authorization also checks the active guild,",
        "  persona, audience, case, controls, operator allowlist and actual platform state.",
        "  Operator synchronization and private receipts are not autonomous model tools.",
        "- Required arguments appear without a suffix. `?` marks an optional field.",
        "  Guild, agent and bot identity are always server-bound.",
        "",
        "| Operation | Group · effect | Arguments | Baseline / limits |",
        "|---|---|---|---|",
    ]
    for name, spec in sorted(catalog.items(), key=lambda item: (item[1].group, item[0])):
        params = ", ".join(
            f"`{n}{'' if f.is_required() else '?'}`" for n, f in spec.args.model_fields.items()
        )
        legacy = "new" if name not in old else "v1"
        note = (legacy + " " + NOTES.get(name, "")).strip()
        rows.append(f"| `{name}` | {spec.group} · {spec.impact} | {params or '—'} | {note} |")
    return "\n".join(rows) + "\n"


if __name__ == "__main__":
    (ROOT / "docs/tools.md").write_text(inventory(), encoding="utf8", newline="\n")
