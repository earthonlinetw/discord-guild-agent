# Tool inventory · DGA v2

Generated with `python -m scripts.tool_inventory`. This is a schema/handler inventory,
**not** a claim of live compatibility. No live guild was accessed.

- v1: 86 active names. v2: 119 total registered operations.
- 85 v1 names retained with scoped contracts; 34 additions. Old signatures are not drop-in compatible.
- `prune_members` is intentionally retired. Its count-based interface cannot guarantee a
  fixed set of authorized targets. Use `prune_members_preview`; targeted moderation
  has separate permissions, identity checks, a plan and per-target verification.
- Group labels are for discovery. Authorization also checks the active guild,
  persona, audience, case, controls, operator allowlist and actual platform state.
  Operator synchronization and private receipts are not autonomous model tools.
- Required arguments appear without a suffix. `?` marks an optional field.
  Guild, agent and bot identity are always server-bound.

| Operation | Group · effect | Arguments | Baseline / limits |
|---|---|---|---|
| `attachment_import` | artifacts · internal | `discord_message_id`, `attachment_id` | new |
| `file_copy` | artifacts · internal | `file_id`, `destination_name`, `destination_scope?` | new |
| `file_create` | artifacts · internal | `name`, `text_content`, `format`, `visibility?` | new |
| `file_delete` | artifacts · internal | `file_id`, `expected_version` | new |
| `file_edit` | artifacts · internal | `file_id`, `expected_version`, `replace_text` | new |
| `file_export` | artifacts · internal | `file_id`, `authorized_destination` | new |
| `file_extract_text` | artifacts · read | `file_id`, `max_chars?` | new |
| `file_list` | artifacts · read | `scope?`, `prefix?`, `cursor?` | new |
| `file_read` | artifacts · read | `file_id`, `start_line?`, `end_line?`, `byte_start?`, `byte_end?`, `limit?`, `version?` | new |
| `file_search` | artifacts · read | `scope?`, `prefix?`, `cursor?`, `query`, `limit?` | new |
| `file_stat` | artifacts · read | `file_id` | new |
| `cancel_wakeup` | attention · internal | `wakeup_id` | new |
| `cancel_watch` | attention · internal | `watch_id` | new |
| `defer_task` | attention · internal | `task_id`, `due_at`, `reason` | new |
| `list_wakeups` | attention · read | — | new |
| `request_reassessment` | attention · internal | `event_refs`, `purpose` | new |
| `schedule_wakeup` | attention · internal | `purpose`, `due_at`, `context_refs?`, `priority?` | new |
| `set_channel_attention` | attention · internal | `channel_id`, `mode`, `expires_at`, `reason` | new |
| `watch_event` | attention · internal | `predicate`, `purpose`, `expires_at`, `cooldown` | new |
| `create_category` | channels · mutate | `name` | v1 |
| `create_channel` | channels · mutate | `name`, `category_id?`, `nsfw?`, `topic?` | v1 Read-back includes the requested age restriction. |
| `create_forum_channel` | channels · mutate | `name`, `category_id?`, `nsfw?`, `topic?`, `tags?` | v1 Read-back includes age restriction and tag names. |
| `create_stage_channel` | channels · mutate | `name`, `category_id?` | v1 |
| `create_voice_channel` | channels · mutate | `name`, `category_id?`, `bitrate?`, `user_limit?` | v1 |
| `delete_channel` | channels · destructive | `channel_id` | v1 |
| `edit_channel` | channels · mutate | `channel_id`, `name?`, `nsfw?`, `topic?`, `tags?`, `slowmode_delay?`, `category_id?`, `remove_from_category?` | v1 Allowlisted target; type-aware NSFW and forum tags; no implicit tag removal. |
| `edit_channel_position` | channels · mutate | `channel_id`, `position` | v1 |
| `get_channel_info` | channels · read | — | v1 |
| `get_voice_participants` | channels · read | — | v1 |
| `list_categories` | channels · read | — | v1 |
| `propose_layout` | channels · mutate | `nodes`, `apply?` | new |
| `set_channel_slowmode` | channels · mutate | `delay` | v1 |
| `discover_tools` | core · read | `query?`, `group?`, `cursor?` | new |
| `get_context` | core · read | `ref`, `offset?`, `limit?` | new |
| `get_state` | core · read | — | new |
| `record_plan` | core · internal | `steps`, `success` | new |
| `show_task` | core · read | — | new |
| `skip_response` | core · read | `reason` | v1 |
| `consult_agent` | council · internal | `purpose`, `event_refs`, `seconds?`, `agent` | new |
| `start_council` | council · internal | `purpose`, `event_refs`, `seconds?` | v1 One bounded independent ballot per configured voter; no public debate. |
| `create_invite` | guild · mutate | `max_age?`, `max_uses?` | v1 Finite use count and TTL; no invitation secret returned. |
| `create_scheduled_event` | guild · mutate | `name`, `start_time`, `end_time`, `location`, `description?` | v1 External event with explicit start, end and location. |
| `create_webhook` | guild · mutate | `name` | v1 Credential and URL never returned. |
| `delete_emoji` | guild · destructive | `resource_id` | v1 |
| `delete_invite` | guild · destructive | `invite_ref` | v1 Uses an opaque management reference for an invite created by this bot. |
| `delete_scheduled_event` | guild · destructive | `resource_id` | v1 |
| `delete_sticker` | guild · destructive | `resource_id` | v1 |
| `delete_webhook` | guild · destructive | `resource_id` | v1 |
| `edit_guild` | guild · destructive | `name` | v1 Name only, with explicit destructive delegation and a plan. |
| `get_audit_log` | guild · read | `limit?` | v1 IDs and action types only, private operations scope. |
| `get_server_info` | guild · read | — | v1 |
| `list_available_emojis` | guild · read | — | v1 |
| `list_emojis` | guild · read | — | v1 |
| `list_invites` | guild · read | — | v1 |
| `list_scheduled_events` | guild · read | — | v1 |
| `list_stickers` | guild · read | — | v1 |
| `list_webhooks` | guild · read | — | v1 |
| `analyze_image` | media · disclose | `message_id`, `attachment_id`, `prompt?` | v1 Optional media extra + vision role, source attachment IDs only. |
| `create_emoji` | media · mutate | `message_id`, `attachment_id`, `name` | v1 Only an approved attachment ID, validated 128×128 PNG/JPEG. No arbitrary URL. |
| `change_nickname` | members · mutate | `member_id`, `nickname` | v1 |
| `get_member_info` | members · read | `member_id` | v1 |
| `list_members` | members · read | `limit?` | v1 |
| `delete_memory` | memory · internal | `ref` | v1 Note reference instead of guild/category key. |
| `recall_memory` | memory · read | `query`, `limit?` | v1 |
| `store_memory` | memory · internal | `category`, `key`, `value`, `event_refs` | v1 Scoped source refs required. Never a protected policy. |
| `add_reaction` | messages · publish | `message_id`, `emoji` | v1 |
| `bulk_delete_messages` | messages · destructive | `message_ids` | v1 Per-message verification; never repeat verified siblings. |
| `crosspost_message` | messages · publish | `message_id` | v1 |
| `delete_message` | messages · destructive | `message_id` | v1 |
| `edit_message` | messages · publish | `content`, `message_id` | v1 |
| `get_channel_history` | messages · read | `limit?` | v1 |
| `get_message` | messages · read | `message_id` | v1 |
| `get_pinned_messages` | messages · read | `limit?` | v1 |
| `pin_message` | messages · publish | `message_id` | v1 |
| `read_image` | messages · read | `message_id` | v1 Attachment metadata only; no signed URLs. |
| `reply_message` | messages · publish | `content`, `message_id` | v1 One origin channel and a stable nonce. No fallback send after uncertainty. |
| `search_messages` | messages · read | `limit?`, `query` | v1 |
| `send_message` | messages · publish | `content` | v1 Only the originating publication scope; no mentions by default. |
| `unpin_message` | messages · publish | `message_id` | v1 |
| `ban_member` | moderation · destructive | `member_id` | v1 No deletion of message history. |
| `create_automod_rule` | moderation · mutate | `name`, `keywords`, `enabled?` | v1 Keyword block rules only. |
| `delete_automod_rule` | moderation · destructive | `resource_id` | v1 |
| `edit_automod_rule` | moderation · mutate | `resource_id`, `name`, `keywords`, `enabled?` | v1 Bot-owned keyword rules only. |
| `kick_member` | moderation · destructive | `member_id` | v1 |
| `list_automod_rules` | moderation · read | — | v1 |
| `list_bans` | moderation · read | `limit?` | v1 |
| `move_member` | moderation · mutate | `channel_id`, `member_id` | v1 |
| `mute_member` | moderation · mutate | `member_id` | v1 |
| `prune_members_preview` | moderation · read | `days?` | v1 Read only; not authorization to execute a prune. |
| `remove_timeout` | moderation · mutate | `member_id` | v1 |
| `timeout_member` | moderation · mutate | `member_id`, `duration_seconds` | v1 |
| `unban_member` | moderation · mutate | `user_id` | v1 |
| `unmute_member` | moderation · mutate | `member_id` | v1 |
| `enact_policy` | policies · internal | `proposal_id` | new |
| `propose_policy` | policies · internal | `purpose`, `event_refs`, `seconds?`, `name`, `rule`, `expected_version`, `review_seconds` | new |
| `send_dm` | receipts · publish | — | v1 Opt-in /ask notification only; no model-selected recipient. |
| `add_roles_bulk` | roles · privilege | `role_id`, `member_ids` | v1 One receipt per member, bounded by mutation budget. |
| `assign_role` | roles · privilege | `role_id`, `member_id` | v1 Operator-listed cosmetic roles only. Management grants go through cases. |
| `create_role` | roles · privilege | `name`, `color?` | v1 Cosmetic, zero permissions. No arbitrary grants. |
| `delete_role` | roles · destructive | `role_id` | v1 |
| `edit_role` | roles · privilege | `name`, `color?`, `role_id` | v1 Cosmetic name/color only. |
| `edit_role_position` | roles · privilege | `role_id`, `position` | v1 Only within a contiguous band of delegated cosmetic roles. |
| `list_permissions` | roles · read | — | v1 |
| `list_roles` | roles · read | — | v1 |
| `permission_audit` | roles · read | — | new |
| `remove_role` | roles · privilege | `role_id`, `member_id` | v1 Cosmetic only; case-managed roles require an attributable grant. |
| `set_channel_permissions` | roles · privilege | `channel_id`, `deny` | v1 Only bounded additional posting restrictions. Never grant access. |
| `switch_subscription_channel` | routing · internal | `channel_id`, `seconds?` | v1 Temporary public focus only; no audience mixing. |
| `load_skill` | skills · read | `name?` | new |
| `archive_thread` | threads · mutate | — | v1 |
| `create_forum_post` | threads · publish | `content`, `title`, `tag_ids?` | v1 |
| `create_thread` | threads · publish | `message_id`, `name`, `auto_archive_duration?` | v1 |
| `edit_thread` | threads · mutate | `name?`, `auto_archive_duration?`, `slowmode_delay?` | v1 |
| `list_active_threads` | threads · read | — | v1 |
| `unarchive_thread` | threads · mutate | — | v1 |
| `cite_sources` | web · read | `source_ids` | new |
| `web_fetch` | web · disclose | `url_or_result_id`, `max_chars?`, `extract_mode?` | new |
| `web_read_section` | web · read | `source_id`, `offset?`, `query?`, `limit?` | new |
| `web_search` | web · disclose | `query`, `max_results?`, `recency?`, `domain_filters?` | new |
