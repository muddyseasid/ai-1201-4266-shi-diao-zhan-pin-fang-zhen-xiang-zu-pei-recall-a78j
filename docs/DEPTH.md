# 规则和回归索引

## 功能模块

| 模块 | 使用者动作 | 入口 | 核心文件 | 回归测试 |
|---|---|---|---|---|
| M1 packing_dictionary | 组合词条按业务域和有效期解析，再沿别名展开。 | `packing_dictionary.service` | `src/cratefit/packing_dictionary/rewrite.py` `src/cratefit/packing_dictionary/contracts.py` | `tests/test_packing_dictionary.py` |
| M2 crate_stock | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `crate_stock.service` | `src/cratefit/crate_stock/retrieval.py` `src/cratefit/crate_stock/contracts.py` | `tests/test_crate_stock.py` |
| M3 depot_routes | 库点间搬运距离和上门回路约束 | `depot_routes.service` | `src/cratefit/depot_routes/transitions.py` `src/cratefit/depot_routes/contracts.py` | `tests/test_depot_routes.py` |
| M4 cavity_fit | 比较内腔安全余量并限制可翻转货物 | `cavity_fit.service` | `src/cratefit/cavity_fit/decisions.py` `src/cratefit/cavity_fit/contracts.py` | `tests/test_cavity_fit.py` |
| M5 handling_flags | 需要吊架或防倾标识时检验物料版本 | `handling_flags.service` | `src/cratefit/handling_flags/decisions.py` `src/cratefit/handling_flags/contracts.py` | `tests/test_handling_flags.py` |
| M6 crate_hold | 待复检的防震箱禁止租配 | `crate_hold.service` | `src/cratefit/crate_hold/decisions.py` `src/cratefit/crate_hold/contracts.py` | `tests/test_crate_hold.py` |
| M7 crate_quote | 按交付门槛生成业务动作，附参考数据和诊断。 | `crate_quote.service` | `src/cratefit/crate_quote/publication.py` `src/cratefit/crate_quote/contracts.py` | `tests/test_crate_quote.py` |

## 边界回归

| 编号 | 业务边界 | 处理位置 | 测试 |
|---|---|---|---|
| TRAP-54 | 更新词条后下一次检索使用新展开。 | `src/cratefit/packing_dictionary/rewrite.py` | `tests/test_packing_dictionary.py::TestBusinessRules::test_replacement_drops_previous_expansion` |
| TRAP-50 | 两个召回通道用名次合并，重复候选未重复占位。 | `src/cratefit/crate_stock/retrieval.py` | `tests/test_crate_stock.py::TestBusinessRules::test_reciprocal_ranking` |
| TRAP-42 | 未来版本及撤回记录被排除。 | `src/cratefit/crate_stock/retrieval.py` | `tests/test_crate_stock.py::TestBusinessRules::test_visibility_clock` |
| TRAP-43 | 没有可交付候选时给出空动作和原因。 | `src/cratefit/crate_quote/publication.py` | `tests/test_crate_quote.py::TestBusinessRules::test_empty_decision` |
| TRAP-53 | 同条业务记录重放时其他写请求不会改写结果；重排在预期版本中确定。 | `src/cratefit/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_request_does_not_inherit_previous_candidates` |
| TRAP-26 | 两个调用方不能用同一旧版本各自推进发布。 | `src/cratefit/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_stale_revision_does_not_publish` |
| TRAP-14 | 同一批内重复业务键被一并隔离。 | `src/cratefit/packing_dictionary/service.py` | `tests/test_packing_dictionary.py::TestBusinessRules::test_reject_duplicate_references` |
| TRAP-20 | 存在环时只保留已经确定的最短合法路径。 | `src/cratefit/depot_routes/transitions.py` | `tests/test_depot_routes.py::TestBusinessRules::test_transfer_cycle` |

## 交接路线调度（布展租配入口）

`fit-crate` 在词语召回前由 `depot_routes.prepare` 按当前生效通道规则与本单 `facts.haul_distance_cap` 规划唯一路线（`RouteChoice`），仓点独立召回、候选打分（`warehouse_transfer` 信号与 `crate_quote.publication.operational_priority` 排序）和签发推荐单（`handover_route` / `handoff_route` 与 `transfer_path`）共用同一计划。

| 业务边界 | 处理位置 | 回归测试 |
|---|---|---|
| 跨仓箱不命中查词，只要预算内有路就从仓点通道召回（尺寸仍需容得下展品）。 | `src/cratefit/crate_stock/retrieval.py::domain_lane` | `tests/test_route_dispatch.py::SampleScenarioRegression::test_seed_demand_recalls_unmatched_crate_via_depot_and_attaches_routes` |
| 通道规则更新停用路段（窗口关闭或删除）后经该路段的路线失效；仍有替代路线的箱改走新路并出单。 | `src/cratefit/depot_routes/transitions.py::plan_routes` | `tests/test_route_dispatch.py::RouteDispatchEndToEnd::test_closed_segment_invalidates_route_but_alternative_recalls_unmatched_crate` |
| 运距预算内找不到路线的箱直接淘汰（词语命中时计 `depot_out_of_range`）；预算边界含等号。 | `src/cratefit/depot_routes/transitions.py::route_budget` `evaluate_transfers` | `tests/test_route_dispatch.py::RouteDispatchEndToEnd::test_budget_without_route_eliminates_crate`、`RouteEngineUnit::test_request_budget_overrides_edge_caps_and_boundary_is_inclusive` |
| 近路多一次中转交接与直达多占运距的权衡：路线广义路程 = 运距 + `HANDOVER_PENALTY * handovers`，排序同时使用路程与交接风险。 | `src/cratefit/depot_routes/transitions.py::RouteChoice`、`src/cratefit/crate_quote/publication.py::operational_priority` | `tests/test_route_dispatch.py::RouteDispatchEndToEnd::test_ranking_balances_distance_and_handover_risk`、`RouteEngineUnit::test_route_choice_balances_distance_and_handovers` |
| 签发推荐单的交接路线必须与打分时使用的那条一致（同一 `RouteChoice`，结果与 `context.route_dispatch` 逐条相等）。 | `src/cratefit/crate_quote/publication.py::result_record` | `tests/test_route_dispatch.py::RouteDispatchEndToEnd::test_recommendation_carries_the_same_route_used_for_scoring` |
