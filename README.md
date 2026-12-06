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

# 单元测试
python3 -m unittest discover -s tests -v

# 编译检查
python3 -m compileall -q scoring_room scripts tests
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
  canonical.py      # Decimal 精确数值、JSON/哈希工具
  errors.py
  model.py          # 行情、申报、批次、命中证据数据模型
  market.py         # 原始行情解析、校验、断档识别、版本哈希
  declarations.py   # 原申报与评议批次解析
  paths.py          # 两种棒内走法、逐段命中、分类、路线重放
  index.py          # 行情版本可复用路线索引
  engine.py         # 共享棒整组最坏值、穷举核对、路线查询
  room.py           # 离线存储、申报/索引/成绩/核对门面
  cli.py            # 命令行入口
examples/           # 题目基准、前棒变体、三笔跨棒权重申报
tests/              # unittest 回归测试
scripts/run_acceptance.py
```
