# 离线障碍预测记分室

一个纯 Python 标准库实现的离线记分室。研究员在开棒前提交“虚拟多头先碰上界（记 1）还是先碰下界（记 0）”的概率；评议席按**同一份行情、同一条完整可行走法**计算整组加权平方误差的最坏值，并决定是否在损失预算内签本期成绩。

## 1. 不可违背的记分规则

1. 每根分钟棒只允许两种连续直行整段走法：
   - `1 / OHLC`：`开 → 高 → 低 → 收`，该棒共享先后为“先高后低”；
   - `0 / OLHC`：`开 → 低 → 高 → 收`，该棒共享先后为“先低后高”。
2. 价格从订单上下界之间出发；碰到上界记 `y=1`，碰到下界记 `y=0`，边界触及算命中。
3. 同一根棒内所有仍在该棒首次定方向的订单，共享同一个棒内先后位 `x_b`。不能给一单选 OHLC、给另一单选 OLHC 来拼一个组成绩。
4. 未命中委托可跨多棒续查。某棒之前出现原始行情断档，或到截止棒仍未触及，订单进入 `undetermined_orders`，单列，不伪造 0/1。
5. 批次损失：

   \[
   L(\boldsymbol{x})=\sum_i w_i(p_i-y_i(\boldsymbol{x}))^2
   \]

   其中 `x` 是一条覆盖全部棒的完整路线。签约条件为：

   \[
   \max_{\text{同一完整可行路线}} L(\boldsymbol{x}) \le \text{budget}
   \]

   预算相等可以签；预算小于最坏值必须退。

### 为什么最坏值可以按棒独立求上界

对一笔从起始棒开盘位于两界之间的订单，其首个“可达决策棒”由原始高低点决定，与走法选择无关：

- 若该棒只有 `high >= upper`，两种走法都先碰上界；
- 若只有 `low <= lower`，两种走法都先碰下界；
- 若两者同时成立，OHLC 必先碰上界，OLHC 必先碰下界，结果正好等于该棒的共享位 `x_b`。

因此，每个模糊棒上的组损失是该棒共享变量的函数；不同订单只在自己的首个决策棒受变量影响。程序对每个模糊棒求“整组在该棒先高/先低的合计损失”的较大值，再把所有选中的棒选择拼成**一条完整路线**重放。小行情版本还会穷举全部 `2^N` 条路线交叉核对。

## 2. 快速验证

```bash
# 题目三个关键情形 + 三笔跨棒、不同权重申报 + 断档/截止未定件
python3 scripts/run_acceptance.py

# 教案审批台/分馆借阅端：甲留料、乙周末课、两笔越界交易、延期/退料/失约、借用范围
python3 scripts/run_lending_acceptance.py

# D1_REOPEN：预算 0.99999999999999999 首次判退，落盘后按当时门槛复查仍判退
python3 known_issues/rounding.py

# 单元测试（含精度重开回归与借阅台账回归，共 21 例）
python3 -m unittest discover -s tests -v

# 编译检查
python3 -m compileall -q scoring_room library_room scripts tests

# 一键全量
make all
```

验收脚本会断言：

- 单棒 `O=C=10, H=12, L=8`，两单界 `[9,11]`，预报 `1/0`、权重各 1：
  - 预算 `1`：两条共享路线的组损失都是 `1`，签；
  - 预算 `0.5`：最坏 `1 > 0.5`，退。
- 第二单在前一根以 OHLC 先触上、第一单在当前棒以 OLHC 先触下：
  - 同一两棒路线 `R-10` 同时实现，组最坏 `2`，预算 `1` 退；
  - 不会把两单在不同棒/不同路线下的个体最坏值错误地放到同棒冲突场景。
- 三笔跨棒申报 `ACC-001/002/003`，权重 `2/3/5`：
  - 全名单最坏 `4.25`，预算 `5` 签；
  - 只保留 b1 同棒两单时最坏 `3`，预算 `3` 边界签；
  - 全名单预算 `4` 退；
  - 评议席改用本批权重 `1/1/1` 时最坏 `1.25`，预算 `1.25` 边界签。

## 3. CLI 工作流

所有命令都支持 `--store DIR` 指定离线数据目录，默认 `./scoring_room_data`。

```bash
# 1) 录入行情版本（原始棒 + 可选断档声明）
python3 -m scoring_room market add examples/cross_bar_three/market.json \
  --store /tmp/score-room

# 2) 录入研究员原申报；文件可以是一笔对象，也可以是申报数组
python3 -m scoring_room declaration add examples/cross_bar_three/declarations.json \
  --store /tmp/score-room

# 3a) 预备可复用索引：同一行情版本只建一次
python3 -m scoring_room index build mv-three-crossbar \
  --store /tmp/score-room

# 3b) 或者不建全局索引，复评时使用 --mode direct，只针对本批求解
python3 -m scoring_room review run examples/cross_bar_three/batch_list_1_all.json \
  --store /tmp/score-room --mode index

# 4) 读回原申报
python3 -m scoring_room declaration show ACC-002 --store /tmp/score-room

# 5) 查看/核对成绩；verify 会重新读取原申报和原始行情并重算
python3 -m scoring_room review list --store /tmp/score-room
python3 -m scoring_room review show <review_id> --store /tmp/score-room
python3 -m scoring_room review verify <review_id> --store /tmp/score-room

# 6) 新批次复评，并记录 based_on_review_id 血缘
python3 -m scoring_room reevaluate <review_id> \
  --batch examples/cross_bar_three/batch_list_3_tight.json \
  --store /tmp/score-room

# 7) 从该版本查回每条可行全程及逐单命中结果
python3 -m scoring_room routes mv-three-crossbar \
  --order ACC-001 --order ACC-002 --order ACC-003 \
  --limit 8 --store /tmp/score-room
```

`review run --json`、`review show --json`、`routes --json`、`review verify` 输出机器可读 JSON。

## 4. 输入格式

### 行情版本 `market.json`

```json
{
  "version_id": "mv-three-crossbar",
  "interval_seconds": 60,
  "bars": [
    {"bar_id": "b1", "timestamp": "2026-12-02T10:00:00+08:00",
     "open": 10, "high": 12, "low": 8, "close": 10}
  ],
  "gaps": [{"after_bar_id": "b1"}]
}
```

- `version_id` 是成绩绑定的行情版本号；程序同时计算原始棒规范化内容的 `content_hash`。
- 支持 `open/o`、`high/h`、`low/l`、`close/c` 别名。
- 断档可通过 `gaps`、棒上 `gap_before: true`，或按 `interval_seconds` 检测时间戳跳格声明。
- 同一 `version_id` 若对应不同内容哈希，存储层拒绝覆盖。

### 原申报 `declaration.json`

```json
{
  "order_id": "ACC-003",
  "market_version_id": "mv-three-crossbar",
  "start_bar_id": "b2-inside",
  "upper": 11,
  "lower": 9,
  "prob_up": 0.5,
  "weight": 5,
  "deadline_bar_id": "b3-decision",
  "note": "开棒前提交；可跨棒续查"
}
```

`prob_up` 是“先碰 upper”的概率，取值 `[0,1]`。`weight` 是该申报的默认权重；评议批次可以覆盖。单号原申报不可被不同内容覆盖。

### 评议批次 `batch.json`

```json
{
  "batch_id": "meeting-list-1-all-budget-5",
  "market_version_id": "mv-three-crossbar",
  "budget": 5,
  "selections": ["ACC-001", "ACC-002", "ACC-003"]
}
```

也可以在批次中指定评议席权重：

```json
{
  "batch_id": "review-weights",
  "market_version_id": "mv-three-crossbar",
  "budget": 1.25,
  "selections": [
    {"order_id": "ACC-001", "weight": 1},
    {"order_id": "ACC-002", "weight": 1},
    {"order_id": "ACC-003", "weight": 1}
  ],
  "weights": {"ACC-001": 1}
}
```

`selections` 还接受字符串数组、`order_ids` 或 `orders` 别名。同一批次内单号不可重复；不同行情版本的单不能放进同一组共同路线评分。

## 5. 成绩记录包含什么

每条 `reviews/rev_*.json` 明确保存：

- `review_id`、创建时间、求解模式（`index` / `direct` / `auto`）、可选 `based_on_review_id`；
- 批次哈希、行情 `version_id + content_hash`、每笔原申报哈希；
- 若使用索引，保存 `index_id` 和索引摘要；
- `budget`、`worst_loss`、`best_loss`、`budget_margin`、`decision`、`signed`；
- 每个共享棒的先高/先低整组合计损失、选中的共享位和是否平局；
- 一条可回放最坏路线：`route_id=R-<bits>`、每棒 `orientation`、三段直线端点、共享先后；
- 该最坏路线下逐单 `y`、命中棒、边界、段位置、平方误差和加权损失；
- 小版本的全路线穷举核对及所有达到最坏值的 `route_id`；
- `undetermined_orders`：断档或截止未触及件及原因。

路线位串按原始棒顺序排列：第 `i` 位为 `1` 表示该棒走 OHLC，为 `0` 表示 OLHC。例如 `R-10` 表示第一棒 OHLC、第二棒 OLHC，是题目“第二单前一根先上、第一单当前棒先下”的同一条共同走法。

## 6. 两种交付方式

### 预备索引模式（默认 `--mode index`）

`index build` 对每个行情版本一次性规范化原始棒、校验 OHLC、生成两根合法棒路径模板、共享先后规则和小版本完整路线目录；索引 ID 由行情内容哈希决定。会议中连续换三次名单时，三次 `review run --mode index` 复用同一 `index_id`，只重新执行本批订单分类和整组求解。

### 逐批复评模式（`--mode direct`）

不依赖全局索引，直接读取该版本原始棒和共享先后约束，针对当前名单求整组上界，并把所选完整路线写入成绩。适合名单只评一次、或希望省去预备全局索引开销的场景。`routes` 仍可从该版本查回每条可行走法和逐单原始结果。

两种模式生成的成绩都绑定行情版本哈希和具体共享走法；断档/截止未定件始终单列。

## 7. Python API

```python
from scoring_room.room import ScoringRoom

room = ScoringRoom("/tmp/score-room")
market = room.add_market({"version_id": "mv-demo", "bars": [...]})
room.add_declaration({"order_id": "O1", ...})
record = room.review_batch(batch_payload, mode="index")
print(record["result"]["worst_loss"], record["result"]["signed"])
print(room.verify_review(record["review_id"])["ok"])
```

## 8. 目录

```text
scoring_room/
  canonical.py      # Decimal 精确数值、JSON/哈希工具（落盘精确字面量、读回 Decimal）
  errors.py
  model.py          # 行情、申报、批次、命中证据数据模型
  market.py         # 原始行情解析、校验、断档识别、版本哈希
  declarations.py   # 原申报与评议批次解析
  paths.py          # 两种棒内走法、逐段命中、分类、路线重放
  index.py          # 行情版本可复用路线索引
  engine.py         # 共享棒整组最坏值、穷举核对、路线查询
  room.py           # 离线存储、申报/索引/成绩/核对门面
  lending.py       # 教案审批台/借阅端：风险档、申请入口、预约、借阅单、回执、生命周期、借用范围
  lending_cli.py   # loan/branch/borrower/course/plan/reservation/scope 命令
  library.py        # 借阅门面的 library 命名再导出（LibraryRoom 等别名）
  cli.py            # 命令行入口（记分室 + 借阅台子命令）
library_room/        # 独立包名入口：python -m library_room ...（同一套实现）
examples/           # 题目基准、前棒变体、三笔跨棒权重申报、library_story/ 借阅剧情夹具
tests/              # unittest 回归测试（记分 + D1 精度重开 + 借阅台账）
scripts/run_acceptance.py          # 记分室题目验收
scripts/run_lending_acceptance.py  # 借阅端甲/乙剧情与全部闸门验收
known_issues/rounding.py           # D1_REOPEN 随附预算重开例
```

## 9. 两个账面精度与 D1_REOPEN 重开契约

“校内纸面下注”（记分室）与“模拟授课”（借阅台账）是两本账，但都必须使用同一套
**精确 Decimal 账面**：

- 落盘 JSON 时，`canonical.write_json` 通过 `json_dumps_exact` 把 `Decimal` 写成
  完整精度的裸数字字面量（不经过 `float`）；读回时 `read_json` 用
  `parse_float=Decimal`，`0.99999999999999999` 这样的门槛不会被 double 抹成
  `1.0`。整数键位/计数仍是 `int`，统一经 `D()` 归一为 Decimal 比较。
- CLI 标准输出（`--json` 的展示路径）仍可用 `json_safe` 宽松转 float，因为
  既有契约只要求数值相等；**持久化与复查路径不允许浮点漂移**。
- `known_issues/rounding.py` 复现的缺陷正是：预算
  `0.99999999999999999 < 1` 时首次 `review run` 正确判退（`signed=false`），
  旧实现落盘后预算变 float `1.0`，`review verify` 重算翻成可签。修复后该脚本
  退出码为 0，`review verify` 的 `decision/status/worst_loss` 检查全部为 ok，
  即**原评审可以按照当时的门槛复查**。回归见
  `tests/test_precision_reopen.py`。
- 借阅端的分馆容量、风险档最坏损失、回执快照同样走这套编解码；
  `tests/test_lending_room.py::test_extreme_capacity_precision_stable_after_reopen`
  证明容量 `0.99999999999999999` 对最坏损失 `1` 的拒退在重开台账后保持不变。

旧起点快照保存在独立 git 工作树 `/tmp/vertical-2404-old-start`（分支
`old-start-2404`，提交 `df9bd3f`），其中仍可复现修复前的 D1 失败。

## 10. 教案审批台与分馆借阅端

### 10.1 领域映射

| 剧情词 | 系统对象 | 来源/规则 |
| --- | --- | --- |
| 教案（哪一版可借） | `Material` / `MaterialVersion`（`material_id@version`） | 生产端发表，正文随回执实交 |
| 精确风险档 | `RiskProfile`（`rp_…`） | 只从**实际完成并落盘的评分批次** `review_id` 建立 |
| 同棒共用条件下的最坏损失 | `profile.worst_loss`（Decimal）+ `shared_route.route_id/bits` | 直接取评分引擎的共享路线整组上界，不拼接个体最坏值 |
| 当时的门槛 | `profile.budget_at_review` | 原样保留批次预算，供按当时门槛复查 |
| 分馆 | `Branch`（`branch_id`） | `approved_courses`（获准课程/课堂用途）、`risk_capacity`（仅有的一项课堂风险容量，Decimal）、`classroom_slots`（同日课堂位，默认 1） |
| 借阅人 | `Borrower`（`borrower_id`） | 固定身份登记；风险档由服务端权威给出，申请单不得改写 |
| 正常申请入口 | `LendingDesk.apply_application(payload)` / `loan apply` | 所有受理与业务拒退都返回结构化结果并落 `applications/` |
| 借阅单 / 回执 | `Loan`（`loan_…`）/ `Receipt`（`rcpt_…`，含 `claim_token` 与教案正文） | 受理即实交可领取教案与回执 |
| 留料 / 保下一次借料权 | `Reservation`（`hold` / `next_right`） | 资格核验通过才建预约；转换时再核准当期场景与容量位 |
| 延期 / 退料 / 失约 | `extend_loan` / `return_loan` / `declare_default`（`sweep_defaults`） | 事件入 `events/` 并写入借阅单 history；退料出退料回执 |
| 已发表借用范围 | `published_scope()` / `loan scope` / `published_manifest()` | 发表版本、风险档、各分馆容量/课程可借性、在借与预约足迹 |

借阅台账与记分室**共用同一个 `--store` 根目录**：成绩在 `<store>/reviews`，
借阅台账在 `<store>/lending/{branches,borrowers,courses,materials,profiles,
reservations,applications,loans,receipts,events,scope}`。

### 10.2 正常申请入口的九道核验（结果里逐项可见）

`apply_application` 不把业务违规变成异常，而是返回
`{accepted, decision, status, reason, checks, loan?, receipt?, delivery?}`，
并把申请与结果持久化到 `applications/app_*.json`：

1. `borrower_registered` — 固定借阅人已登记；
2. `branch_registered` — 分馆已登记；
3. `course_approved` — 申请的课堂用途 `course_id` 在分馆 `approved_courses` 内
   （**同一风险档换到没获准该课程的分馆 → `course_not_approved_for_branch`**）；
4. `material_published` — 教案版本已发表、在借用范围内；
5. `risk_profile_bound` — 版本绑定了已完成评分批次的风险档；
6. `risk_tier_unaltered` — 申请单自带的 `risk_tier/risk_profile_id/worst_loss`
   必须与生产端权威档完全一致（**固定借阅人改掉风险档 →
   `risk_tier_mismatch`**）；
7. `scenario_reverified` — `reverify=true`（或台账默认开启）时调用
   `ScoringRoom.verify_review` 重算原批次，并比对风险档所引最坏损失；
8. `risk_capacity_fit` — 精确判定 `profile.worst_loss <= branch.risk_capacity`，
   边界相等可借（与记分预算规则一致），超出 → `risk_capacity_exceeded`；
9. `classroom_slot_available` — 同一分馆同一办课日/用课窗口的在借单不超过
   `classroom_slots`（默认仅一项课堂风险容量），冲突 →
   `classroom_capacity_occupied`，可改走预约保下一次借料权或改期。

两笔越界交易（改档、换未授权分馆）在
`scripts/run_lending_acceptance.py` 与 `tests/test_lending_room.py` 中都通过
**同一个 `loan apply` / `apply_application` 入口**断言其结构化拒退结果，且不
产生借阅单。

### 10.3 甲与乙的当期剧情（两种策略都能办成正常单）

随仓夹具在 `examples/library_story/`（`branches.json`、`borrowers.json`、
`courses.json`、`reservation_jia_hold.json`、`reservation_yi_next.json`、
`apply_yi_weekend.json`、`apply_tamper_tier.json`、
`apply_wrong_branch.json`）。完整可复现剧情见
`scripts/run_lending_acceptance.py`（固定 `as_of=2026-12-06`）：

1. 先用记分室跑 `examples/one_bar`、`prior_bar`、`cross_bar_three` 的批次，
   得到最坏损失 `1 / 2 / 3 / 4.25 / 1.25` 的已完成成绩；
2. `plan publish` 从这些 `review_id` 发表 `LP-ONE-BAR@v1`（R1, 1）、
   `LP-PRIOR@v1`（R2, 2, R-10）、`LP-CROSS-PAIR@v1`（R3, 3）、
   `LP-CROSS-ALL@v1`（R4, 4.25）、`LP-WEIGHTS@v1`（R2, 1.25）等版本；
3. **甲**：`reservation create reservation_jia_hold.json`（`hold`，留到
   2026-12-11，办课 12-10）→ `reservation convert RSV-JIA-HOLD` 经正常入口
   转成当期正常单，拿到 `loan_*` 与含教案正文、`claim_token` 的 `rcpt_*` 回执，
   `loan claim <loan_id> --token <token>` 实交教案；
4. **乙（路线 B：接件前重新核准）**：`loan apply apply_yi_weekend.json`
   （`reverify=true`，办课 2026-12-12 周末）→ 场景复查 ok、`4.25 <= 5`、与甲
   的 12-10 课堂位不重叠 → 受理出回执；
5. **乙（路线 A：先保下一次借料权）**：`reservation create
   reservation_yi_next.json`（`next_right`，用符合容量的 R2 档）→
   `reservation convert RSV-YI-NEXT` → 当期正常单；
6. 生命周期：`loan extend <id> --days 3 --reason ...`（延期）、
   `loan return <id> --note ...`（退料，出退料回执并释放课堂位）、
   `loan due --as-of ...`（到期数/逾期清单）、过期单由
   `loan sweep-defaults --as-of ...` 登记失约（或 `loan default <id>`）。

### 10.4 查询已发表的借用范围

```bash
# 全量范围：版本/风险档/档表/分馆容量与授权/在借与预约
python3 -m scoring_room scope --store /tmp/score-room

# 只看某分馆当前能正式借出哪些版本（精确容量 + 课程过滤）
python3 -m scoring_room scope --branch BR-CENTRAL --store /tmp/score-room --json

# Python API
from scoring_room.lending import LendingDesk   # 或 scoring_room.library.LibraryRoom
desk = LendingDesk("/tmp/score-room")
desk.published_scope(branch_id="BR-SOUTH")     # 南屿馆（容量 2）只含 worst<=2 的版本
desk.lendable_versions("BR-SOUTH")
desk.lendable_branches("LP-CROSS-ALL@v1")      # 容量与课程双满足的分馆
desk.published_manifest()                      # scope/published.json 发表清单
```

`published_scope` 对每个版本同时给出 `capacity_fit_branches`（只过风险容量）、
`course_approved_branches`（只过课程授权）与 `cross_lendable_branches`
（两者交集，即“仍可合法跨馆借出”的分馆）——这正是审批台回答“能把什么材料
正式借给哪个分馆”的依据。

### 10.5 借阅端 Python API 速览

```python
from scoring_room.lending import LendingDesk

desk = LendingDesk("/tmp/score-room")   # 与 ScoringRoom 共用 store
desk.add_course({"course_id": "C1", "title": "概率入门"})
desk.add_branch({"branch_id": "B1", "approved_courses": ["C1"],
                 "risk_capacity": "5", "classroom_slots": 1})
desk.add_borrower({"borrower_id": "JIA", "name": "甲"})

pub = desk.publish_material_version({
    "material_id": "LP-1", "version": "v1", "title": "教案",
    "course_id": "C1", "review_id": "rev_xxxxxxxxxxxx",
    "content": {"outline": [...]},
})

app = desk.apply_application({
    "borrower_id": "JIA", "branch_id": "B1", "course_id": "C1",
    "material_version_id": "LP-1@v1", "class_date": "2026-12-10",
    "reverify": True,
}, as_of="2026-12-06")
assert app["accepted"] and app["loan"] and app["receipt"]

desk.create_reservation({... "kind": "hold" | "next_right" ...}, as_of=...)
desk.convert_reservation("RSV-...", {"due_date": "2026-12-11"}, as_of=...)
desk.extend_loan(loan_id, extra_days=3, reason="续用")
desk.return_loan(loan_id, note="归还")
desk.sweep_defaults(as_of="2026-12-06")
desk.due_overview(as_of="2026-12-06")
```

门面别名 `LibraryRoom / LibraryDesk / LoanDesk / ApprovalDesk /
LessonPlanDesk / BorrowingDesk` 均指向 `LendingDesk`；另有独立包
`library_room`（`python -m library_room ...`）与模块 `scoring_room.library`
再导出同一 API。所有命令都支持 `--store DIR`（默认 `./scoring_room_data`），
JSON 输出使用精确 Decimal 字面量。
