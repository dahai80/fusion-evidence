# fusion-evidence

[English](README.md) | 简体中文

Fusion monorepo 的跨切审计证据能力：append-only、防篡改的 hash 链日志，checkpoint 游标导入，quarantine 隔离，以及 content-addressed 发布/恢复。

回答一个问题：*这笔业务动作发生过吗？被篡改过吗？谁来追责？*

## 状态

v0.1.2 — 四个能力全部实现，并已在真实 fusion-console pilot 日志上验证（80 行：40 事件，含 20 个 revision，重放零开销，零隔离）；含面向跨语言消费方的 UDS JSON-RPC 服务面、结构化导入报告（revision/quarantine 可观测）、租户作用域 blob 契约（法务 hold + 类型化恢复）。63 个测试全过，ruff 干净，CI 覆盖 push/PR。纯标准库。

## 安装

```bash
cd /Users/dahai/fusion && source .venv/bin/activate
cd fusion-evidence && pip install -e ".[test]"
pytest tests/
```

## CLI 用法

```bash
# 追加一条事件（payload 走 stdin，逐行 fsync，入 hash 链）
echo '{"decision": "accept"}' | fusion-evidence append \
  --journal data/journal.jsonl --kind g1_decision --source console \
  --fact-keys '{"external_id": "E1"}'

# 校验 hash 链（被篡改时退出码 1）
fusion-evidence verify --journal data/journal.jsonl

# 导入 checkpoint 游标之后的事件（暂停等人时退出码 2；
# malformed 行进隔离区，游标永不越过它）
fusion-evidence import --journal data/journal.jsonl \
  --state data/state.json --quarantine-dir data/quarantine

# 同上，针对 fusion-console pilot 日志（events.jsonl，只读）：
fusion-evidence import --journal ~/.fusion/fusion-console/business-team/pilot/default/events.jsonl \
  --state data/state.json --quarantine-dir data/quarantine --format console

# 将字节发布进 content-addressed 存储并记录引用
cat evidence.bin | fusion-evidence publish --root data/store --ref --meta '{"run": "r1"}'

# 清理超过 24h 宽限期的孤儿对象和残留临时文件
fusion-evidence recover --root data/store

# 游标 + 链健康状况
fusion-evidence status --journal data/journal.jsonl --state data/state.json

# 运行 UDS JSON-RPC 服务，供跨语言消费方（Go 守护进程）使用：
# 换行分隔的 JSON-RPC 2.0，共享密钥认证存于 0600 token 文件。
# 配置 schema 与方法表见 docs/design.md §6。
fusion-evidence serve --config service.json
```

## 设计

完整格式规格、导入语义和库 API：[docs/design.md](docs/design.md)。架构、与 `fusion-eval` / `fusion-bench` 的硬边界、核心不变式见 [CLAUDE.md](CLAUDE.md)。变更记录：[CHANGELOG.md](CHANGELOG.md)。

代码布局：`src/fusion_evidence/` — `journal.py`（append-only hash 链）、`checkpoint.py`（游标导入、篡改暂停）、`quarantine.py`（malformed 行保留）、`store.py`（content-addressed 发布/恢复）、`cli.py`。测试在 `tests/`。

## 能力范围

- **Hash 链日志** — append-only JSONL，逐行 fsync，event_id 由稳定事实键派生
- **Checkpoint 导入** — 基于游标的重放 + 哈希校验；分歧证据暂停等人；revision、隔离行、游标结构化上报；内置 pilot checkpoint 迁移
- **Quarantine** — malformed 行原样隔离，游标不推进
- **发布 / 恢复** — 原子不覆盖的 content-addressed 存储，带宽限期的孤儿回收
- **UDS JSON-RPC 服务** — `evidence.append/verify/import/publish/recover/status` 及 `publish_blob`/`recover_blob`/`add_hold`/`release_hold` 走 Unix domain socket，共享密钥认证，服务 Go/远程消费方

## 硬边界

1. 证据 **append-only、永不覆盖**；eval/bench 的实验数据随重跑刷新。不共享存储、不共享 schema。
2. 证据 **只记录事实，不做判定** — 评分与验收归属 `fusion-eval`。
3. eval/bench 可作为证据消费方单向发布 run manifest — 单向、可选、随时可断。

### 篡改 vs Revision

篡改指 **checkpoint 游标之下**的行在导入后字节发生变化 — 导入暂停等人。游标之上，同 `event_id` 不同内容的行是 **revision**：console 会对同一外部事实重复观察（决策演进时共用同一 event_id，因为其 `event_id` 只由 source + kind + 稳定事实键派生），新行作为追加证据导入。完全相同的重放是 no-op。

## 许可

专有 — Fusion 内部项目。
