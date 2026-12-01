# 净水站滤芯替代检索的请求和发布契约

## pick 请求字段

| 字段 | 类型 | 样例 |
|---|---|---|
| `plant` | 业务范围编码 | `delta-intake` |
| `subject` | 稳定业务主体编码 | `preview-operator` |
| `text` | 查询原文，最多 1000 字符 | `ＦＸ－１２` |
| `at` | 含时区偏移的时间，仅值班回放使用 | `2030-06-05T14:00:00Z` |
| `request_id` | 当期幂等键，可选 | `desk-preview` |
| `limit` | 1 到 30 条 | `3` |

`facts` 接受下表字段，数字必须有限，时间统一转为 UTC。`!` 或 `-` 可在单独的检索词前表示排除。普通查询的业务时点由服务器确定。

| 业务字段 | 类型 | 示例 |
|---|---|---|
| `connector` | `text` | `"cx10"` |
| `medium` | `text` | `"brackish"` |
| `pressure_kpa` | `number` | `420` |
| `units` | `number` | `2` |
| `max_microns` | `number` | `25` |

## 状态与生效

`publication` 唯一标记一张变更单，`expected_cursor` 是发单时查询到的记录游标。`changes` 包含 `put` 和 `delete` 操作。`cartridge` 是主记录类型，属性明细可查看 `sample_data/cartridge-opening.json`。`alias` 指向主记录，`signal` 保存上游观测，`block` 保存独立运行禁用。一个变更单内同一记录只接受一次。非法普通录入按行隔离，破损停用命令使整张变更单回滚。

发布和代际切换串行提交。`generation` 表示被读到的目录，`cursor` 表示最近成功的目录写操作。切换旧代际时当前停用登记仍然生效。`valid_from` 包含起始时点，`valid_until` 到达即失效。读取方先锁定一个发布视图，再沿检索、资质判断、结果编排及回执写入传递版本。

`signal` 记录以属性 `peak_kpa`（亦接受 `peak_pressure_kpa`、`pressure_peak_kpa`）给出高脉动泵房的启动压峰观测，`target` 指向单个滤芯或等于泵房范围，`valid_from`/`valid_until` 界定观测有效期。同一候选存在多条时取有效期覆盖决策时点的最高压峰；已过期观测不计入，仅用于说明拒绝理由。

## 压峰签收

签收按下列顺序核验承压：

1. 额定耐压 `rated_kpa` 不高于已知压峰（**含**等于）时，`insufficient_pressure_rating`，不得签收。
2. 承压余量（额定耐压减压峰；无压峰时减运行压力）低于 40 kPa 且压峰记录缺失或过期时，`pending_peak_verification`，暂不签收，留待复核；不进 `pickable_cartridges`，列入 `review_required`。
3. 孔径 `microns` 超过请求 `max_microns` 时，`filtration_spec_mismatch`，不得签收。

候选排序依据（`handover.primary_basis.order`）：先取孔径最贴近工艺要求的细滤件，其次取启动压峰后承压余量更大者，再次取余量库存、原铭牌优先与召回强度。首个候选的排序依据写入 `handover.primary_basis`。

## 结果

正常动作 `issue-cartridge-pick` 会返回 `pickable_cartridges` 及入选来源。无法自动裁决时返回 `request-vessel-confirmation`，`reasons` 按业务拒绝原因汇总。`review_required` 列出暂缓签收候选项、原因及各自复核截止（`review_by`）。回执绑定主体、即时授权组和发布游标，重试相同幂等键可凭回执复现当期决策。`as_of` 为决策时点，`decision_window` 列明复核截止时点：`valid_by_choice` 为可签收候选的窗口，`review_by_choice` 为暂缓候选的复核截止。授权变化、运行禁用生效或回执到期后，重新查询需要使用新的幂等键。

回执另记 `material_digest`：仅覆盖目录、授权与停用状态并排除 `signal` 观测。压峰记录迟到只推进代际和 `cursor`，不改 `material_digest`，原回执仍可依据原单签收；目录或停用状态变化则同时改变 `material_digest` 或安全计数，原回执随即失效。

值班签收可调用 `POST /cartridge/receipts/{identity}/reconcile-pick?scope=delta-intake`，请求体为 `{"choice":"候选标识"}`。调用者须具备当期回执的主体和授权组。签收时按当期压峰复核所选：额定耐压不高于压峰或孔径超标则拒绝；原单暂缓的候选在复核截止前、且当期压峰已覆盖时可按原单签收（库存按目录重算）。服务保存首次签收时间、回执版本及业务证据。

