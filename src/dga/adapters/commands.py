"""Private command responses. Only configured recovery identities control the runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import discord
from discord import app_commands

from ..domain import Blocked, Scope, pack
from ..store import Tx

if TYPE_CHECKING:
    from ..app import App

type Interaction = discord.Interaction[discord.Client]


class Private:
    def __init__(self, interaction: Interaction):
        self.interaction = interaction

    async def defer_private(self) -> None:
        await self.interaction.response.defer(ephemeral=True, thinking=True)

    async def finish_private(self, text: str) -> None:
        await self.interaction.edit_original_response(
            content=text[:1950], allowed_mentions=discord.AllowedMentions.none()
        )


def scoped(app: App, agent: str, i: Interaction, *, operator: bool = False) -> Scope:
    guild = app.settings.guilds.get(str(i.guild_id))
    if not guild or agent not in guild.agents or not i.guild_id or not i.channel_id:
        raise Blocked("not_found")
    if operator and str(i.user.id) not in guild.operators:
        raise Blocked("not_found")
    s = Scope(guild=str(i.guild_id), channel=str(i.channel_id), agent=agent)
    app.settings.guild(s)
    return s


def register(app: App, agent: str, tree: app_commands.CommandTree[discord.Client]) -> None:
    private = app.interactions.handle
    admin = app_commands.Group(name="admin", description="試任管理身分組申請")
    cases = app_commands.Group(name="case", description="查詢、補件或撤回自己的案件")
    tree.add_command(admin)
    tree.add_command(cases)

    @admin.command(name="apply", description="申請已開放的管理身分組，不需管理員權限")
    async def apply(i: Interaction, role_option: str, statement: str) -> None:
        async def submit() -> str:
            key = await app.cases.submit(
                scoped(app, agent, i), str(i.user.id), str(i.id), statement, role_option
            )
            return f"已受理，案件編號 `{key}`。請用 /case status 查詢。"

        await private(Private(i), submit)

    @admin.command(name="options", description="查看可申請的角色、條件與複查期限")
    async def options(i: Interaction) -> None:
        async def show() -> str:
            g = app.settings.guild(scoped(app, agent, i))
            return (
                "\n".join(
                    f"{k}：{r.eligibility}（{r.review_seconds} 秒後複查）"
                    for k, r in g.roles.items()
                )
                or "目前沒有開放申請。"
            )

        await private(Private(i), show)

    @tree.command(name="report", description="提交私密檢舉，請只提供與案件相關的證據")
    async def report(i: Interaction, statement: str) -> None:
        async def submit() -> str:
            key = await app.cases.submit(
                scoped(app, agent, i), str(i.user.id), str(i.id), statement
            )
            return f"已受理，案件編號 `{key}`。"

        await private(Private(i), submit)

    @cases.command(name="status", description="僅查詢自己在本頻道提交的案件")
    async def status(i: Interaction, case_id: str | None = None) -> None:
        async def read() -> str:
            s = scoped(app, agent, i)
            if case_id:
                return pack(await app.cases.status(s, str(i.user.id), case_id))
            rows = await app.store.rows(
                """SELECT id,phase FROM cases WHERE guild=? AND applicant=? AND
                   scope=?||id ORDER BY updated DESC LIMIT 10""",
                (s.guild, str(i.user.id), s.key[:-1]),
            )
            return "\n".join(f"`{r['id']}` {r['phase']}" for r in rows) or "沒有案件。"

        await private(Private(i), read)

    @cases.command(name="amend", description="補充相關資料或對拒絕提出申覆")
    async def amend(i: Interaction, case_id: str, statement: str) -> None:
        async def submit() -> str:
            await app.cases.amend(
                scoped(app, agent, i), str(i.user.id), case_id, str(i.id), statement
            )
            return "已收到補充資料。"

        await private(Private(i), submit)

    @cases.command(name="withdraw", description="撤回待處理的申請；已派出的操作會另外查核")
    async def withdraw(i: Interaction, case_id: str) -> None:
        async def submit() -> str:
            await app.cases.amend(scoped(app, agent, i), str(i.user.id), case_id, str(i.id))
            return "已記錄撤回，請查詢案件執行狀態。"

        await private(Private(i), submit)

    @tree.command(name="ask", description="提出私密請求，回覆可用 /tasks 查詢")
    @app_commands.describe(notify="同意在一小時內收到一次私訊提醒，不包含請求內容（需伺服器啟用）")
    async def ask(i: Interaction, request: str, notify: bool = False) -> None:
        async def submit() -> str:
            key = await app.interactions.petition(
                scoped(app, agent, i), str(i.user.id), str(i.id), request, notify=notify
            )
            return f"已受理，任務 `{key}`。"

        await private(Private(i), submit)

    @tree.command(name="tasks", description="僅查詢或控制自己的普通任務")
    async def tasks(
        i: Interaction,
        task_id: str | None = None,
        action: Literal["status", "pause", "resume", "cancel"] = "status",
    ) -> None:
        async def read() -> str:
            s = scoped(app, agent, i)
            actor = str(i.user.id)
            if not task_id:
                rows = await app.store.rows(
                    """SELECT id,state,held,cancel_requested FROM tasks WHERE guild=? AND agent=?
                       AND owner=? AND substr(scope,1,length(?))=? AND kind IN ('petition','direct')
                       ORDER BY created DESC LIMIT 10""",
                    (s.guild, agent, actor, s.key[:-1], s.key[:-1]),
                )
                return pack(rows) if rows else "沒有任務。"
            if action == "status":
                return await app.interactions.status(s, actor, task_id)
            row = await app.store.read(
                lambda t: t.require(
                    """SELECT scope FROM tasks WHERE id=? AND owner=? AND kind IN ('petition','direct')""",
                    (task_id, actor),
                )
            )
            actual = Scope.parse(row["scope"])
            if actual.key.rsplit(":", 1)[0] != s.key.rsplit(":", 1)[0]:
                raise Blocked("not_found")
            return await app.queue.manage(actual, task_id, action, owner=actor)

        await private(Private(i), read)

    @tree.command(name="agent-status", description="查詢本 Agent 的運作模式與急停狀態")
    async def agent_status(i: Interaction) -> None:
        async def read() -> str:
            s = scoped(app, agent, i)
            stopped, _ = await app.store.read(lambda t: t.controls(s.guild, s.agent))
            return f"{agent} · {app.settings.guild(s).mode} · {'stopped' if stopped else 'running'}"

        await private(Private(i), read)

    async def control(i: Interaction, stop: bool) -> str:
        guild = str(i.guild_id)
        g = app.settings.guilds.get(guild)
        if (
            not g
            or agent not in g.agents
            or str(i.user.id) not in g.operators
            or str(i.channel_id) != g.recovery_channel
        ):
            raise Blocked("not_found")
        await app.queue.control(guild, stop)
        return (
            "已停止新操作，已送出的請求仍須查核。"
            if stop
            else "已恢復接收工作；已取消的工作不會復活。"
        )

    @tree.command(name="stop", description="復原頻道限定：停止本伺服器所有 Agent 的新操作")
    async def stop(i: Interaction) -> None:
        await private(Private(i), lambda: control(i, True))

    @tree.command(name="resume", description="復原頻道限定：恢復本伺服器的工作")
    async def resume(i: Interaction) -> None:
        await private(Private(i), lambda: control(i, False))

    @tree.command(name="logs", description="操作員查看本頻道的精簡稽核紀錄")
    async def logs(i: Interaction) -> None:
        async def read() -> str:
            s = scoped(app, agent, i, operator=True)
            return pack(
                await app.store.rows(
                    "SELECT at,kind,code FROM audit WHERE scope=? ORDER BY seq DESC LIMIT 10",
                    (s.key,),
                )
            )

        await private(Private(i), read)

    async def notes(i: Interaction, summaries: bool) -> str:
        s = scoped(app, agent, i, operator=True)
        return pack(
            await app.store.rows(
                """SELECT id,title,kind FROM notes WHERE scope=? AND (kind='summary' OR ?=0)
               AND expires>? AND NOT EXISTS(SELECT 1 FROM deliveries d JOIN json_each(notes.refs) x
               ON d.event=x.value WHERE d.scope=notes.scope AND d.revoked)
               ORDER BY created DESC LIMIT 8""",
                (s.key, int(summaries), app.store.clock()),
            )
        )

    @tree.command(name="memory", description="操作員查看本頻道的記憶索引")
    async def memory(i: Interaction) -> None:
        await private(Private(i), lambda: notes(i, False))

    @tree.command(name="summary", description="操作員查看本頻道的摘要索引")
    async def summary(i: Interaction) -> None:
        await private(Private(i), lambda: notes(i, True))

    @tree.command(name="clear", description="操作員設定當前頻道的對話歷史截點，不取消案件與複查")
    async def clear(i: Interaction) -> None:
        async def change() -> str:
            s = scoped(app, agent, i, operator=True)

            def apply_cutoff(t: Tx) -> None:
                t.run("UPDATE sessions SET cleared=? WHERE scope=?", (t.now, s.key))
                t.run(
                    "UPDATE deliveries SET revoked=1,excerpt='',attachments='[]',state='revoked' WHERE scope=?",
                    (s.key,),
                )
                t.run("UPDATE attention SET topic='',prior='' WHERE scope=?", (s.key,))
                t.revoke_derivatives()
                t.audit(s.key, "context", "", "cleared")

            await app.store.write(apply_cutoff)
            return "已清除對話上下文，這不是資料刪除請求。"

        await private(Private(i), change)

    @tree.command(
        name="max-tool-calling-rounds", description="操作員設定此頻道的回合上限，不得高於主設定"
    )
    async def rounds(i: Interaction, limit: int) -> None:
        async def change() -> str:
            s = scoped(app, agent, i, operator=True)
            if not 1 <= limit <= app.settings.limits.rounds:
                raise Blocked("limit_exceeded")
            await app.store.write(
                lambda t: t.run(
                    """INSERT INTO preferences(scope,rounds,updated) VALUES(?,?,?) ON CONFLICT(scope)
                   DO UPDATE SET rounds=excluded.rounds,updated=excluded.updated""",
                    (s.key, limit, t.now),
                )
            )
            return f"下一次執行起最多 {limit} 回合。"

        await private(Private(i), change)

    @tree.command(name="verbose", description="操作員：顯示最近的步驟代碼，永不公開參數或內容")
    async def verbose(i: Interaction) -> None:
        async def read() -> str:
            s = scoped(app, agent, i, operator=True)
            return pack(
                await app.store.rows(
                    """SELECT s.phase,s.code FROM steps s JOIN runs r ON r.id=s.run JOIN tasks t ON t.id=r.task
                   WHERE t.scope=? ORDER BY s.seq DESC LIMIT 12""",
                    (s.key,),
                )
            )

        await private(Private(i), read)
