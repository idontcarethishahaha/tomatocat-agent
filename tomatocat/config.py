from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:
    import tomli as tomllib


@dataclass
class LLMConfig:
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    enable_thinking: bool = False
    multimodal: bool = False


@dataclass
class MemoryConfig:
    enabled: bool = True
    memory_window: int = 40
    vector_enabled: bool = True
    # 每晚记忆整固（dream）：拉齐 MEMORY.md 与向量库里重复/冲突/过期的记忆
    dream_enabled: bool = True
    dream_interval_hours: int = 24
    dream_min_turns: int = 5


@dataclass
class CLIChannelConfig:
    enabled: bool = True
    socket: str = "127.0.0.1:8768"


@dataclass
class TelegramChannelConfig:
    enabled: bool = False
    token: str = ""
    allow_from: list[str] = field(default_factory=list)


@dataclass
class QQChannelConfig:
    enabled: bool = False
    bot_uin: str = ""
    allow_from: list[str] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)


@dataclass
class WebChannelConfig:
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 8080


@dataclass
class ChannelsConfig:
    cli: CLIChannelConfig = field(default_factory=CLIChannelConfig)
    telegram: TelegramChannelConfig = field(default_factory=TelegramChannelConfig)
    qq: QQChannelConfig = field(default_factory=QQChannelConfig)
    web: WebChannelConfig = field(default_factory=WebChannelConfig)


@dataclass
class AgentConfig:
    system_prompt: str = ""
    max_tokens: int = 8192
    max_iterations: int = 20
    tool_timeout_seconds: int = 60
    # 按风险等级禁用工具（如 ["read-write"] 表示只允许只读工具）
    blocked_tool_risks: list[str] = field(default_factory=list)
    # 工具懒加载：只注入常驻工具 + tool_search，其余工具按需解锁
    lazy_tool_loading: bool = False
    always_on_tools: list[str] = field(default_factory=list)


@dataclass
class MCPConfig:
    enabled: bool = False
    config_file: str = "mcp_servers.json"


@dataclass
class ProactiveTargetConfig:
    channel: str = "telegram"
    chat_id: str = ""


@dataclass
class ProactiveConfig:
    enabled: bool = False
    profile: str = "daily"
    poll_interval_seconds: int = 300
    target: ProactiveTargetConfig = field(default_factory=ProactiveTargetConfig)
    targets: list[ProactiveTargetConfig] = field(default_factory=list)

    def all_targets(self) -> list[ProactiveTargetConfig]:
        """合并 [[proactive.targets]] 与旧的 [proactive.target] 单目标写法。"""
        seen: set[tuple[str, str]] = set()
        merged: list[ProactiveTargetConfig] = []
        for item in list(self.targets) + [self.target]:
            channel = (item.channel or "").strip()
            chat_id = (item.chat_id or "").strip()
            if not channel or not chat_id:
                continue
            key = (channel, chat_id)
            if key in seen:
                continue
            seen.add(key)
            merged.append(ProactiveTargetConfig(channel=channel, chat_id=chat_id))
        return merged


@dataclass
class MemeConfig:
    enabled: bool = True
    meme_dir: str = "memes"


@dataclass
class SchedulerConfig:
    enabled: bool = True
    timezone: str = "Asia/Shanghai"
    default_channel: str = ""
    default_chat_id: str = ""
    # 定时任务额外扇出目标：每个任务执行后除自身目标外，还会发到这些目标
    targets: list[ProactiveTargetConfig] = field(default_factory=list)

    def fanout_targets(self) -> list[tuple[str, str]]:
        """返回去重后的额外推送目标 [(channel, chat_id), ...]。"""
        seen: set[tuple[str, str]] = set()
        result: list[tuple[str, str]] = []
        for item in self.targets:
            channel = (item.channel or "").strip()
            chat_id = (item.chat_id or "").strip()
            if not channel or not chat_id:
                continue
            key = (channel, chat_id)
            if key in seen:
                continue
            seen.add(key)
            result.append(key)
        return result


@dataclass
class ServerConfig:
    port: int = 2238


@dataclass
class Config:
    llm_main: LLMConfig = field(default_factory=LLMConfig)
    llm_fast: LLMConfig = field(default_factory=LLMConfig)
    llm_vl: LLMConfig = field(default_factory=LLMConfig)
    llm_embedding: LLMConfig = field(default_factory=LLMConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    channels: ChannelsConfig = field(default_factory=ChannelsConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    mcp: MCPConfig = field(default_factory=MCPConfig)
    proactive: ProactiveConfig = field(default_factory=ProactiveConfig)
    meme: MemeConfig = field(default_factory=MemeConfig)
    scheduler: SchedulerConfig = field(default_factory=SchedulerConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    plugins_dir: Path = Path("plugins")

    def validate(self) -> list[str]:
        """Return actionable configuration errors without starting services."""
        errors: list[str] = []
        if self.channels.cli.enabled:
            try:
                host, port = self.channels.cli.socket.rsplit(":", 1)
                if not host or not (1 <= int(port) <= 65535):
                    raise ValueError
            except (ValueError, TypeError):
                errors.append("channels.cli.socket must be HOST:PORT with a valid port")
        if self.channels.telegram.enabled and not self.channels.telegram.token:
            errors.append("channels.telegram.token is required when Telegram is enabled")
        if self.channels.qq.enabled and not self.channels.qq.bot_uin:
            errors.append("channels.qq.bot_uin is required when QQ is enabled")
        # 0 表示由系统动态分配端口（桌面客户端用），启动后从 server 实例读取真实端口
        if self.channels.web.enabled and not (0 <= self.channels.web.port <= 65535):
            errors.append("channels.web.port must be between 0 and 65535")
        if self.memory.memory_window < 1:
            errors.append("memory.memory_window must be greater than zero")
        if not (1 <= self.server.port <= 65535):
            errors.append("server.port must be between 1 and 65535")
        if self.proactive.enabled and not self.proactive.all_targets():
            errors.append(
                "proactive 至少需要一个有效目标（[[proactive.targets]] 的 channel + chat_id）"
            )
        return errors

    def validate_or_raise(self) -> None:
        errors = self.validate()
        if errors:
            raise ValueError("Invalid configuration:\n- " + "\n- ".join(errors))

    @classmethod
    def load(cls, path: str | Path = "config.toml") -> Config:
        path = Path(path)
        with open(path, "rb") as f:
            data = tomllib.load(f)

        llm_data = data.get("llm", {})
        main_data = llm_data.get("main", {})
        fast_data = llm_data.get("fast", {})
        vl_data = llm_data.get("vl", {})
        emb_data = llm_data.get("embedding", {})

        agent_data = data.get("agent", {})
        channels_data = data.get("channels", {})
        memory_data = data.get("memory", {})
        mcp_data = data.get("mcp", {})
        proactive_data = data.get("proactive", {})
        meme_data = data.get("meme", {})
        scheduler_data = data.get("scheduler", {})
        server_data = data.get("server", {})

        return cls(
            llm_main=LLMConfig(
                model=main_data.get("model", ""),
                api_key=main_data.get("api_key", ""),
                base_url=main_data.get("base_url", ""),
                enable_thinking=main_data.get("enable_thinking", False),
                multimodal=main_data.get("multimodal", False),
            ),
            llm_fast=LLMConfig(
                model=fast_data.get("model", ""),
                api_key=fast_data.get("api_key", ""),
                base_url=fast_data.get("base_url", ""),
                enable_thinking=fast_data.get("enable_thinking", False),
            ),
            llm_vl=LLMConfig(
                model=vl_data.get("model", ""),
                api_key=vl_data.get("api_key", ""),
                base_url=vl_data.get("base_url", ""),
            ),
            llm_embedding=LLMConfig(
                model=emb_data.get("model", ""),
                api_key=emb_data.get("api_key", ""),
                base_url=emb_data.get("base_url", ""),
            ),
            agent=AgentConfig(
                system_prompt=agent_data.get("system_prompt", ""),
                max_tokens=agent_data.get("max_tokens", 8192),
                max_iterations=agent_data.get("max_iterations", 20),
                tool_timeout_seconds=agent_data.get("tool_timeout_seconds", 60),
                blocked_tool_risks=(
                    agent_data.get("blocked_tool_risks", [])
                    if isinstance(agent_data.get("blocked_tool_risks", []), list)
                    else []
                ),
                lazy_tool_loading=bool(agent_data.get("lazy_tool_loading", False)),
                always_on_tools=(
                    agent_data.get("always_on_tools", [])
                    if isinstance(agent_data.get("always_on_tools", []), list)
                    else []
                ),
            ),
            channels=ChannelsConfig(
                cli=CLIChannelConfig(
                    enabled=channels_data.get("cli", {}).get("enabled", True),
                    socket=channels_data.get("cli", {}).get("socket", "127.0.0.1:8768"),
                ),
                telegram=TelegramChannelConfig(
                    enabled=channels_data.get("telegram", {}).get("enabled", False),
                    token=channels_data.get("telegram", {}).get("token", ""),
                    allow_from=channels_data.get("telegram", {}).get("allow_from", []),
                ),
                qq=QQChannelConfig(
                    enabled=channels_data.get("qq", {}).get("enabled", False),
                    bot_uin=channels_data.get("qq", {}).get("bot_uin", ""),
                    allow_from=channels_data.get("qq", {}).get("allow_from", []),
                    groups=channels_data.get("qq", {}).get("groups", []),
                ),
                web=WebChannelConfig(
                    enabled=channels_data.get("web", {}).get("enabled", False),
                    host=channels_data.get("web", {}).get("host", "127.0.0.1"),
                    port=channels_data.get("web", {}).get("port", 8080),
                ),
            ),
            memory=MemoryConfig(
                enabled=memory_data.get("enabled", True),
                memory_window=memory_data.get("memory_window", 40),
                vector_enabled=memory_data.get("vector_enabled", True),
                dream_enabled=memory_data.get("dream_enabled", True),
                dream_interval_hours=memory_data.get("dream_interval_hours", 24),
                dream_min_turns=memory_data.get("dream_min_turns", 5),
            ),
            mcp=MCPConfig(
                enabled=mcp_data.get("enabled", False),
                config_file=mcp_data.get("config_file", "mcp_servers.json"),
            ),
            proactive=ProactiveConfig(
                enabled=proactive_data.get("enabled", False),
                profile=proactive_data.get("profile", "daily"),
                poll_interval_seconds=proactive_data.get("poll_interval_seconds", 300),
                targets=[
                    ProactiveTargetConfig(
                        channel=str(item.get("channel", "")),
                        chat_id=str(item.get("chat_id", "")),
                    )
                    for item in (proactive_data.get("targets") or [])
                    if isinstance(item, dict)
                ],
                target=ProactiveTargetConfig(
                    channel=proactive_data.get("target", {}).get("channel", "telegram"),
                    chat_id=proactive_data.get("target", {}).get("chat_id", ""),
                ),
            ),
            meme=MemeConfig(
                enabled=meme_data.get("enabled", True),
                meme_dir=meme_data.get("meme_dir", "memes"),
            ),
            scheduler=SchedulerConfig(
                enabled=scheduler_data.get("enabled", True),
                timezone=scheduler_data.get("timezone", "Asia/Shanghai"),
                default_channel=scheduler_data.get("default_channel", ""),
                default_chat_id=scheduler_data.get("default_chat_id", ""),
                targets=[
                    ProactiveTargetConfig(
                        channel=str(item.get("channel", "")),
                        chat_id=str(item.get("chat_id", "")),
                    )
                    for item in (scheduler_data.get("targets") or [])
                    if isinstance(item, dict)
                ],
            ),
            server=ServerConfig(
                port=server_data.get("port", 2238),
            ),
        )
