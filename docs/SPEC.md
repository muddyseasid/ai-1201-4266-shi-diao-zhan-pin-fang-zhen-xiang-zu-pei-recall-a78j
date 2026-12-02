# 石雕展品防震箱租配召回接口与数据契约

箱型与仓点双路候选 → 内腔与可用搬运条件 → 封存登记 → 箱型租配单。同一查询固定读一个 SQLite 版本。配置表不变时，发布复用之前的模块版本；倒排只复制原有效切片并替换受影响的键。

## 业务请求

- `POST /api/fit-crate` 接受 `query`、`scope`、`limit`、`facts` 及可选 `thread`。`query` 最长 480 个字符，结果量上限 20。样本业务字段为 `pickup_depot`, `sculpture_cm`, `handling_mode`, `required_crates`, `haul_distance_cap`, `sculpture_weight`。
- `POST /api/releases` 接受 `command`、`expected`、`reason`、按模块传递的 `operations`、`withdrawals` 或独立 `restore`。每项变更全量替换同键记录，`{"ref":"物料标识","delete":true}` 删除原记录。相同命令重试返回原回执；以同一标识提交不同内容返回 409。
- `GET /api/status` 返回已提交的版本号、当前模块摘要和最近 15 次发布。每条查询也记录版本、请求者和结果数量。有效期及窗口为 `[starts, ends)`，时间字段按 UTC 秒处理，样本用独立重放时钟。
- 结果信用度与候选筛选属于业务规则。主要文本通道以标题、别名和原文的命中权重结合当前可见集合的逆文档频率打分；另一条按业务字段独立召回。秩融合对每路第 r 位累加 `权重 / (常数 + r)`，同分按记录号。窗口、权限、禁用和版本条件仍能淘汰命中项。

## 交接路线与运距预算

查询在词语召回前，以 `facts.pickup_depot` 为起点、当前生效的 `depot_routes` 记录（按 `[starts, ends)` 与作用域过滤；规则更新导致路段窗口关闭或删除后，经该路段的路径不再可用）规划到每个箱型 `depot` 的唯一最短合法路线。路径总运距不得超过本单 `facts.haul_distance_cap`（边界含等号；请求未给预算时沿用通道 `cap` 的最紧约束），环路由最短路径的已确定集合收敛。

- 仓点独立召回只收录预算内仍可达且内腔尺寸兼容的箱型，即使其文本未命中任何查词。
- 候选路线信号同时计入运距与中转交接风险：广义路程为 `distance + HANDOVER_PENALTY * handovers`，其中 `handovers = 经过路段数 - 1`（取件库点即箱库点时为 0）；推荐单排序的次级键使用同一广义路程。
- 预算内无路线的箱型淘汰，原因码 `depot_out_of_range`。
- 每条推荐结果在 `handover_route`（别名 `handoff_route`）与扁平字段 `transfer_path`（路段引用按序）、`transfer_cost`、`transfer_handovers` 中给出交接路线；该路线与仓点召回排序、候选打分及 `context.route_dispatch` 中的计划是同一条 `RouteChoice`，签发时不得另选路径。

## 发布表字段

| 模块表 | 职责 | 字段 |
|---|---|---|
| `packing_dictionary` | 组合词条按业务域和有效期解析，再沿别名展开。 | `form`, `expansions`, `scope`, `priority` |
| `crate_stock` | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `label`, `group`, `field`, `keywords`, `location_code`, `quality`, `depot`, `inside_cm`, `handling`, `available_crates`, `rack_width`, `depot_fee`, `depot_distance`, `dock_height`, `dock_access`, `stack_movements`, `deflection`, `payload_kg`, `wall_density`, `internal_anchor`, `tilt_margin`, `forklift_opening`, `crew_required`, `lift_rating`, `check_cycle`, `damping_index`, `repair_wait`, `shock_count` |
| `depot_routes` | 库点间搬运距离和上门回路约束 | `origin`, `target`, `cost`, `cap` |
| `cavity_fit` | 比较内腔安全余量并限制可翻转货物 | `padding`, `rotates`, `minimum` |
| `handling_flags` | 需要吊架或防倾标识时检验物料版本 | `offers`, `requires`, `unknown` |
| `crate_hold` | 待复检的防震箱禁止租配 | `target`, `mode`, `why` |
| `crate_quote` | 按交付门槛生成业务动作，附参考数据和诊断。 | `group_cap`, `min_score` |

## 异常与恢复

单行时间区间倒置、重复业务键、已删除记录重复删或同一作用域内规则重叠时，发布回执登记原因码，保留同批其他有效变更。
通过 `restore` 指向已提交版本，系统提交一个新的发布号。撤回登记及当前的权限或禁用表继续生效，可由发布者单独调整。
查询降级统一由相同业务路径输出。无匹配时 `result` 为空，`context.decision` 返回带 `no_action` 的结论。
