# CKB Faucet Monitor

独立的 Prometheus exporter，通过 HTTP 获取 [Faucet](https://github.com/RetricSu/ckb-faucet) 状态，通过 CKB JSON-RPC 和 Indexer 查询双钱包链上余额。升级监控不重启 Faucet。

| 数据来源 | 指标 | 周期 |
| --- | --- | --- |
| 内网 Faucet Service | 仅检查 `/healthz` | 30 秒 |
| 公网域名 | 首页、健康、配置、领取历史与详情 | 30 秒 |
| 公网域名 | 无效申请提交探测 | 60 秒 |
| CKB RPC 与 Indexer | 创世块检查、节点和索引高度差 | 30 秒 |
| Indexer get_cells | 两个钱包的 CKB 总量、普通 CKB 和 cWBTC | 60 秒 |
| 可选内网 GET /api/stats | 各资产队列、最早请求年龄 | 15 秒 |

## K8s 安装

在已存在的 ckb-faucet 命名空间部署一个 linux/amd64 Pod。默认按公开镜像部署。若 GHCR 包为私有，请在同一命名空间创建镜像拉取凭据，并在 Deployment 的 Pod 模板中配置 `imagePullSecrets`。

```bash
git clone https://github.com/jiangxianliang007/ckb-faucet-monitor.git
cd ckb-faucet-monitor
kubectl config current-context
kubectl apply -f deploy/configmap.yml -f deploy/deployment.yml -f deploy/service.yml
kubectl -n ckb-faucet rollout status deployment/ckb-faucet-monitor --timeout=300s
```

`deploy/configmap.yml` 已包含两个测试网发币钱包的公开地址。将 `PUBLIC_URL` 留空会关闭全部业务接口探测，内网仍保留健康检查和已配置的队列采集。如使用本地配置，请将命令中的 `deploy/configmap.yml` 替换为 `deploy/configmap.local.yml`。

仅修改 ConfigMap 时，执行以下命令让监控 Pod 加载新配置。

```bash
kubectl apply -f deploy/configmap.yml
kubectl -n ckb-faucet rollout restart deployment/ckb-faucet-monitor
kubectl -n ckb-faucet rollout status deployment/ckb-faucet-monitor --timeout=300s
```

查看监控指标

```bash
kubectl -n ckb-faucet port-forward svc/ckb-faucet-monitor 9108:9108
# 在另一终端查看
curl -fsS http://127.0.0.1:9108/metrics
```

9108 端口只供内网抓取，/healthz 仅表示监控进程可响应。通过 collector_success 和 probe_success 判断采集及各接口状态。

## 指标

统一前缀为 `ckb_faucet_`。wallet 与 asset 均为 ckb 或 cwbtc。

| 指标 | 含义 |
| --- | --- |
| probe_success / probe_http_status / probe_duration_seconds | 按 target 和 route 区分内网及公网探测结果、状态码和耗时 |
| collector_success / collector_timestamp_seconds | 每个采集任务的执行结果与完成时间。HTTP 可用性看 probe_success |
| ckb_balance / plain_ckb_balance | 每钱包的总容量、无 type 且数据为空的容量，单位 CKB |
| cwbtc_balance | 匹配 Pudge cWBTC type script 的余额，16 字节小端，经 10^8 换算 |
| rpc_tip_height / indexer_tip_height | RPC 节点和 Indexer 各自的高度 |
| stats_http_status | 成功解析统计接口响应时的 HTTP 状态码 |
| indexer_lag_blocks | 节点相对 Indexer 领先的块数 |
| stats_enabled | 是否配置队列统计接口 |
| requests / oldest_request_seconds | 按资产和 queued、batched、broadcast 分组的申请数、从最早申请创建到现在的秒数 |
| queue_snapshot_timestamp_seconds | 快照时刻，队列快照超过 60 秒视为失效 |

### 补款提醒

独立监控每 60 秒通过 Indexer 分页查询钱包余额，不做逐个 Cell 的存活校验。Faucet 的统计接口不查询钱包。无需启用 STATS_URL 即可使用余额告警。

| 钱包 | 监控余额 | 默认告警阈值 |
| --- | --- | --- |
| CKB | 普通 CKB | 低于 300001 CKB |
| cWBTC | 普通 CKB，用于容量和手续费 | 低于 1000 CKB |
| cWBTC | cWBTC 代币 | 低于 10000 cWBTC |

低余额持续 5 分钟告警。请按日常发放量调整 prometheus/alerts.yml。普通 CKB 不含代币 Cell 中的容量。余额未扣除在途占用、确认数、费用和找零，不能保证下一笔发放成功。采集失败单独告警。

| route | 请求 | 成功判定 |
| --- | --- | --- |
| home | GET / | 200 HTML |
| health | GET /healthz | 200 且 status 为 ok |
| config | GET /api/config | 200，Pudge Testnet 实模式，启用两种资产 |
| history | GET /api/claims/history?limit=1 | 200，检查列表结构及记录字段 |
| lookup | GET /api/claims/{id} | 查询最近一条记录，检查 ID、资产及状态。无可用记录时请求 -1，预期 404 not_found |
| submit | POST /api/claims | 使用无效资产、空地址和零金额，预期 400 invalid_request |

探测不实际领取，不验证真实到账。公网提交探测只接受预期的无效资产错误。排查 4xx 时注意探测流量。公网探测会经过 WAF 和限流规则，需核对返回内容。

## Prometheus

`prometheus/` 存放采集配置、告警规则和测试文件。`deploy/` 中的 ServiceMonitor 需要集群已安装相应 CRD。

任选一种服务发现方式。使用已有 Service 注解发现，或合并 [静态目标](prometheus/prometheus.yml) 至 Prometheus scrape_configs。Prometheus Operator 可按集群 selector 补齐 [ServiceMonitor](deploy/servicemonitor.yml) 的标签，确认可以发现 ckb-faucet 命名空间。

[告警规则](prometheus/alerts.yml) 通过 rule_files 加载，或将 groups 放入 PrometheusRule.spec。全部规则均为 `warning`，条件连续满足 5 分钟后触发。单个资产排队达到 100 笔或最早排队申请超过 15 分钟时告警。组批和广播中的申请年龄阈值同为 15 分钟。节点规则检查 Indexer 落后超过 20 块，以及最近 15 分钟内 RPC 高度无变化且至少有 5 个样本。余额阈值请按发放量调整。需要强制开启统计接口的环境，可额外对 `ckb_faucet_stats_enabled == 0` 告警。

只将 `alerts.yml` 加载为告警规则。[alerts.test.yml](prometheus/alerts.test.yml) 供 promtool 测试使用。在仓库根目录执行以下命令可验证配置和规则。

```bash
cd prometheus
promtool check config prometheus.yml
promtool check rules alerts.yml
promtool test rules alerts.test.yml
```

## Grafana Dashboard

1. 下载 [CKB Faucet Monitor JSON](grafana/ckb-faucet-monitor.json)，在 Grafana 的 **Dashboards → New → Import** 上传文件。
2. 在看板顶部依次选择 Prometheus 数据源、Job 和 Instance。每次查看一个采集目标，避免把多个副本的钱包余额重复相加。

默认显示最近 6 小时，每 30 秒刷新。首页的 Internal health 展示内网 `/healthz` 状态，Public API 展示公网 6 项探测的当前通过比例，钱包卡片按 [告警规则](prometheus/alerts.yml) 的余额阈值着色。卡片反映当前值，告警还需满足持续时间条件。

队列关闭时 Queue API 显示 OFF。未配置公网探测或采集失败时，相关面板可能没有数据。提交探测预期返回 HTTP 400，是否通过请看 Probe results。
