# 接力签到办理

## 发卡和现场签到

沿 `POST /cards` 递交原有字段。办理接力卡时加 `stamp_halls`，填恰好三个站次的行程及一个含两个不同配置厅名的数组。厅名按第二站、第三站排列。成功沿用原发卡响应。省略 `stamp_halls` 时走普通流程。三个站次以卡上次序为准。

接力卡首站沿 `POST /cards/{id}/checkin` 办理，成功响应在原字段之外提供可转交的 `ticket`。按同一原卡和首站名重投可复领首站的原响应。后两站只能使用各自指定厅的现场入口。

厅端 `POST /stamps` 的 JSON 对象包含 `request_id`、`card_id`、`revision`、`position`、`ticket`。`card_id` 为原发卡响应的 `id`，`position` 为整数 2 或 3，`ticket` 为上一站返回的非空字符串，客户端原样转交。请求的接收厅由监听地址决定。成功响应为 `{"receipt":{...},"ticket":"..."}`。`receipt` 包含 `receipt_id`、`request_id`、`card_id`、`revision`、`position`、`checkpoint` 和 `hall`，各名字和号码均为字符串，`position` 为整数。每张卡每个厅签站次只能首次成立一笔，可在该厅按原请求复领同一响应。另一办理号不能重复实签。接待及两厅可在开场前配置本站资料和校验材料，接力时只凭已持有的合格上站件和本站条件办理。访客提交的声明和凭件按外来输入核验。

## 接待核收和结卡

`POST /cards/{id}/stamps` 接受 `{"ticket":"..."}`，其中 `ticket` 是第二站或第三站现场成功响应中的凭件。成功返回当前卡视图。`GET /cards/{id}` 对接力卡返回同一视图，追加 `proven_through` 和 `stamp_receipts`。前者是从首站起已证的连续到访站数，未签到时为 0。`checkins` 列出已证到访的站名，`next_checkpoint` 指尚欠到访依据的下一站。`stamp_receipts` 只列接待从已收凭件可核对的厅签原执，按站次排序，并保留现场 `receipt` 的原字段和值。迟到件与重复件可补足或复读对应原执，已证站次不能倒退。

场务沿原入口办联网撤门，以该卡在原修订中尚未证实走完的路段作为保护范围。接待从有效末站件证实到访时，同卡已走路段立即退出保护，无需等前站单独送件。其他卡的全部待走路段仍受保护。

沿 `POST /cards/{id}/finish` 结卡。欠任一厅的可核原执时返回 202，卡仍未结。齐备成功返回已结卡视图，按站次列两份实际原执。同号结卡复领及重复核收仍可读回已结视图。

沿用原 JSON 请求上限。新写请求字段缺失、类型或形状错误返回 400。接待端遇到未知卡或未知修订返回 404。厅或卡、修订、站次、前件不符，凭件内容受损，或已成功办理号改参均返回 409，原进度、原执和门状态保持原样。厅端凭请求声明的卡号、修订与上站件核对；两者不符按冲突处理。普通卡的请求和响应照旧。

## 监听和样例

`python3 -B -m desks.loopback --state ./state --config samples/venue.json --port 8000` 启动接待台。用同一场馆配置和对应原厅库启动独立签到监听，例如 `python3 -B -m desks.loopback --state ./state --config samples/venue.json --hall east --port 8001`。另一厅用其厅名及不同端口。两厅在各自原库办现场签到，接待台停机时仍可开厅签服务。三个监听均在 `127.0.0.1` 提供 `GET /ready`，可用时为 HTTP 200 和 `{"ready":true}`。指定 `--port 0` 时由系统分配端口，监听成功后首行打印 `PORT` 和实际端口。

布展员可将 `samples/relay.json` 交 `POST /revisions`。P 到 Q 只经东门 E，Q 到 T 无门。按 `{"revision":"relay","checkpoints":["P","Q","T"],"stamp_halls":["east","west"]}` 发卡，P 签到后先停接待，Q 在东厅签到，东厅停机后 T 在西厅签到。恢复接待并先交 T 的凭件，查卡应已证到 T，此卡不再阻止撤 E。若一张普通在途卡仍须经过 E，则撤 E 仍被拒绝。若前站原执尚不可核对，结卡暂缓，迟交 Q 凭件可补齐。将样例的 `qt` 边也登记为经 W 时，只收到 Q 件的卡仍保护 W。
