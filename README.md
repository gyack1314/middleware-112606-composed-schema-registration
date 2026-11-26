# 事件契约注册中心的可组合版本与发布凭据

定义以 owner/name/rev 为身份。refs 的每项是 owner、name 与闭区间 lo/hi。kind 为 record 或 enum，record 的字段带 id/type/required，enum 的 symbols 为合法值集合。签发凭据 grant 固定完整定义组合。 字段 type 可为 int、str、bool 或 owner/name。记录可嵌套，JSON 对象的字段编号表示为字符串。

本仓库在读取器之外实现了一个**只依赖标准库、可本地持久化**的契约注册中心
（[`contract_registry/`](contract_registry/)），并提供定义登记、承诺配置、
试算与签发、发布引用、历史校验与清理核清入口。

---

## 输入消息

每个 JSONL 文件是一段独立输入记录。每行包括整数秒点 at、消息名称 kind 与对象 record。at 代表中间件收到消息的时刻，同一秒内按行序提交。业务时间和对应回执引用写在 record 中。

- **definition**　owner/name/rev/kind/refs，以及 fields 或 symbols。
- **protect**　subject 保护此前已签发且可读的 grant。
- **propose**　尝试为 subject 的 root（owner/name/rev 三元组）申请 grant，有 until。
- **publish**　subject/pos 使用已签发 grant 登记一条历史事件，含 body。 body 必须可由该凭据对应的已解析定义解释。
- **cancel**　暂停 grant 的后续发布。
- **forget**　subject/through 确认这段位置无需再保留历史定义。
- **remove**　尝试删除 owner/name/rev；hard 表示上游已经丢失。
- **inspect**　查询 grant 或 subject 的历史位置。
- **restart**　注册服务重启。

## 示例

- shared-definition-upgrade-vs-compatibility.jsonl —— 共享枚举升级后，区间选版必须避开旧读者不认识的新符号；精确追新的路线被指出失败依赖。
- dependency-diamond-and-historical-pin.jsonl —— 菱形依赖给出互斥区间与两条牵制路径；取消后历史仍持有定义，forget 后才允许清理。
- field-evolution-and-hard-loss.jsonl —— 字段编号世系、必填/枚举兼容、hard 丢失后凭据不完整归因、清理占用清单。
- resolution-pitfalls-and-namespaces.jsonl —— 同名不同 owner 互不覆盖、缺引用、引用循环。

## 读取演练资料

运行环境为 Python 3.11，只使用标准库。在根目录运行以下命令可核对文件格式及读取接口。

    python3 scenario_reader.py examples
    python3 -m unittest discover -v

资料读取器会按文件统计各类参与方消息的数量。演练记录只描述各参与方交给系统的输入。

---

## 运行注册中心

### 1. 回放整个演练场景（最直接的复核入口）

```bash
# 人类可读的逐行决策 + 牵制路径/兼容失败说明（-v 打印完整结构化细节）
python3 -m contract_registry scenario \
  examples/shared-definition-upgrade-vs-compatibility.jsonl

# 根目录便捷脚本，支持直接把 jsonl 路径当子命令
python3 registry.py examples/dependency-diamond-and-historical-pin.jsonl

# 机器可读 JSON 报告，并落盘
python3 -m contract_registry scenario examples/*.jsonl \
  --report /tmp/report.json --json
```

不带 `--store` 时每个场景使用独立临时目录；传入 `--store DIR` 可跨进程持续维护
同一份注册状态，多个 jsonl 文件会在 `DIR/<场景名>/` 下分别建库，`--fresh` 先清空。

### 2. 维护者单条操作（可持续使用的入口）

所有写操作都立即原子写入 `--store`（默认 `./.contract-registry`，可用环境变量
`CONTRACT_REGISTRY_STORE` 覆盖）。`--at` 为信封秒点；不传则取当前时间（此时
`until` 应填真实截止时间戳）。

```bash
STORE=/tmp/reg
python3 -m contract_registry definition --store $STORE --at 0 \
  --record '{"owner":"base","name":"Mode","rev":1,"kind":"enum",
             "symbols":["run"],"refs":[]}'

python3 -m contract_registry plan --store $STORE \
  --record '{"subject":"pose","root":["sim","Pose",2]}'      # 只试算不签发

python3 -m contract_registry propose --store $STORE --at 2 \
  --record '{"subject":"pose","root":["sim","Pose",1],
             "grant":"old","until":40}'

python3 -m contract_registry protect --store $STORE --at 3 \
  --record '{"subject":"pose","grant":"old"}'

python3 -m contract_registry publish --store $STORE --at 4 \
  --record '{"subject":"pose","pos":1,"grant":"old","body":{"1":"run"}}'

python3 -m contract_registry grant old --store $STORE         # 取回固定解析结果
python3 -m contract_registry verify pose 1 --store $STORE     # 校验历史事件

python3 -m contract_registry cancel  --store $STORE --record '{"grant":"old"}'
python3 -m contract_registry forget  --store $STORE --record '{"subject":"pose","through":1}'
python3 -m contract_registry remove  --store $STORE \
  --record '{"owner":"base","name":"Mode","rev":1,"hard":false}'
```

子命令名与消息 kind 一一对应：`definition / protect / plan / propose /
publish / cancel / forget / remove / inspect`，另有 `grant <名>` 与
`verify <subject> <pos>`、`list` 总览。加 `--json` 只输出结构化结果；单条
操作被拒绝时退出码为 `2`，`verify` 校验不通过为 `3`，`grant` 解析不完整为 `4`。

### 3. Python API

```python
from contract_registry import Registry

reg = Registry.open("./my-registry")
reg.definition({...}, at=0)
reg.protect({"subject": "pose", "grant": "old"}, at=3)

trial = reg.plan({"subject": "pose", "root": ["sim", "Pose", 2]}, at=6)
trial.ok            # False 时：trial.code / trial.message / trial.data
reg.propose({... "grant": "fits", "until": 30}, at=6)

reg.publish({... "body": {"1": "run"}}, at=4)
reg.inspect_grant("fits", at=10)
reg.inspect_position("pose", 1, at=11)
reg.remove({"owner": "base", "name": "Mode", "rev": 1, "hard": True}, at=12)
reg.restart()       # 从 state.json 重新装载，等价于 restart 消息
```

根目录还有一个转发模块 `registry.py`，因此也可以 `from registry import Registry`。

---

## 注册中心保证的语义

### 身份与不可变性

- 类型族身份是 **owner/name**：`base/Mode` 与 `vendor/Mode` 是两个类型，
  各自求交集、各自固定修订，互不覆盖。
- 定义坐标 **owner/name/rev** 内容不可变：用同一三元组提交不同内容会得到
  `revision_conflict`（这正是“相同版本号拿到不同字段意思”的制度性根因）；
  内容完全相同的重复登记按幂等处理。
- grant 保存的是每个类型族的**确切修订 pins** 与内容指纹。之后发布新的共享
  定义修订不会改变任何已签发凭据；引用 grant 永远取回同一份解析组合。

### 解析（resolver）

从根三元组出发沿每条 refs 的 `[lo, hi]` 闭区间收集约束：

- **多路径交集**：同一 owner/name 被多条路径引用时，所有区间求交，交集中
  必须存在当前可用修订；`interval_intersection_empty` 的 `constraints`
  给出每条约束及其依赖路径，例如
  `sim/Pair#1 → a/A#1 ... [1,1]` 与 `sim/Pair#1 → b/B#1 ... [2,2]`。
- **缺引用** `missing_reference`：类型族从未登记、区间内无可用修订，或字段
  使用了外部类型但 refs 未给区间；均带引用路径与已知修订/状态。
- **循环** `cycle_detected`：给出 `cyc/A#1 → cyc/B#1 → cyc/A#1` 的闭环。
- 区间内不同修订的传递 refs 可能不同，因此解析器会回溯枚举具体修订组合，
  再交给兼容层挑选；候选按“修订号从新到旧”优先尝试。

### 字段编号世系

字段以同一 owner/name 下的数字 id 为线上身份，可选的 `name` 仅用于展示、
允许变化。登记新修订时会对照历史：

- 同 id 改变 `type` → `field_meaning_changed`（编号原意被改）；
- id 曾在某修订消失（删除）后又在新修订出现 → `field_id_reused_after_delete`。

问题定义仍留档（登记结果 `lineage_findings`），但解析组合选中问题修订时
propose/plan 以 `lineage_violation` 拒绝签发。

### 承诺与前向兼容（签发闸门）

`protect` 把一份**已签发且当前完整可读**的 grant 加入 subject 的保护集；
一个主题可保护任意多份已上线契约。每次 propose/plan 都对**实际解析出的
pins** 重新核对全部保护承诺，不能因根三元组没变就默认兼容。

核对方向是“**新组合写出的合法 JSON 必须被旧读者理解**”，按字段 id 对齐：

| 新写法 | 代号 | 含义 |
| --- | --- | --- |
| 删掉旧端 required 编号 | `required_field_missing` | 新数据必然遗漏旧端必填字段 |
| 旧 required 被降级为 optional | `required_field_may_be_omitted` | 新合法数据可能遗漏 |
| 同 id 改变标量/外部类型 | `field_type_changed` / `uninterpretable_type` | 旧端无法按原意解释 |
| 新枚举符号超出旧枚举集合 | `enum_out_of_range` | 新端可能写出旧端不认识的值 |

每个失败都带 `dependency`（失配的类型族）、从根到依赖的 `path`、
`against_grant`（对哪份受保护承诺失败）以及新旧 rev/符号。新增的可选编号
旧读者会直接忽略，不构成失败。

若一个结构组合不满足承诺，解析器会继续尝试区间内更旧的修订——因此
`Pose#2 refs Mode[1,2]` 会放弃会引入 `idle` 的 `Mode#2`、选择 `Mode#1`，
从而满足旧读者。报告中的 `attempts` 保留每个候选组合的结论与首批阻断代号，
可据此复现“为什么最新路线不能用于同一主题”。

### body 解释

publish 时按 grant 的 pins 严格校验 body：记录是 id 字符串键的对象；
必填 id 必须出现；未知 id、类型不符（`true` 不会被当成 int）、枚举越界、
嵌套记录错误都会得到 `body_invalid` 与 JSON 路径（如 `$.1.2`）。

### 凭据生命周期、清理与历史

- grant 在 `until`（含当秒）之前可用于 publish；超期 → `grant_expired`。
- `cancel` 后新发布 → `grant_cancelled`；已登记事件与 grant pins 仍保留，
  `inspect subject pos` 仍可取回确切定义并重新校验。
- `forget subject through N` 把 `pos <= N` 的事件释放（之后 inspect 得到
  `event_forgotten/retained=false`），解除其定义保留占用。
- 普通 `remove hard:false` 前会核清两类法定占用，并在 `remove_blocked` 中列出：
  - `active_grants`：未取消且当前未过 `until`、pins 到该修订的签发；
  - `retained_events`：尚未 forget 的历史事件（经其 grant pins）。

  两者皆空才置为 `removed`。已取消/已过期且无历史的 grant 不构成占用。
  盘点结果始终额外给出 `protected_promises`（哪些主题承诺保护 pin 了该修订的
  grant）；若清理使受保护承诺变得不可完整取回，返回
  `protected_promise_warning`，此后该主题的试算会以
  `protected_contract_incomplete` 失败关闭，直到用相同内容重新登记恢复。
- `remove hard:true` 表示上游已彻底丢失：正文被清除、状态置 `lost`，操作
  成功但返回 `incomplete_grants` 指出哪些凭据从此解析不完整；随后
  `inspect grant` → `grant_incomplete`，`inspect subject pos` →
  `history_incomplete` 并列出缺失三元组，引用它的新 publish 也会被拒。

### 持久化与 restart

状态保存在 store 目录的 `registry-state.json`，每次变更经临时文件 +
`os.replace` 原子落盘。`restart` 消息（或 `Registry.restart()` / 重新
`Registry.open(dir)`）重新装载后，定义、pins、保护集、事件与 forget 水位
全部仍在。

## 测试

```bash
python3 -m unittest discover -v
```

除仓库原有的读取器测试外，[`test_contract_registry.py`](test_contract_registry.py)
覆盖四个示例场景的关键结论，以及交集/循环/缺引用/命名空间、兼容矩阵、
字段世系、body 校验、截止与取消、清理占用、hard 丢失归因和跨重启持久化。
