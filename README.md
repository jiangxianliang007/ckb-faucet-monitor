# CKB Faucet Monitor

[CKB Faucet](https://github.com/RetricSu/ckb-faucet) 的测试网监控服务。通过 Grafana 查看领币接口是否可用、请求在哪个阶段堆积，以及 CKB 和 cWBTC 发币钱包何时需要补款。

[部署清单](deploy/) · [告警规则](prometheus/alerts.yml) · [Grafana Dashboard](grafana/ckb-faucet-monitor.json)

## 监控架构

```mermaid
flowchart TB
    publicAPI["Faucet 公网入口"] -->|6 项接口探测| monitor
    service["Faucet Service"] -->|健康状态与队列快照| monitor
    rpc["CKB RPC"] -->|网络与区块高度| monitor
    indexer["CKB Indexer"] -->|索引高度与钱包余额| monitor

    monitor("CKB Faucet Monitor") -->|"/metrics · 9108"| prom[("Prometheus")]
    prom -->|指标查询结果| grafana["Grafana 看板"]
    prom -->|告警事件| alerts["Alertmanager"]

    classDef source fill:#edf5ff,stroke:#5084bd,color:#17365d
    classDef exporter fill:#075e54,stroke:#05836f,color:#ffffff
    classDef storage fill:#fff3df,stroke:#d88934,color:#793b08
    classDef output fill:#f2edff,stroke:#8773ca,color:#382768
    class publicAPI,service,rpc,indexer source
    class monitor exporter
    class prom storage
    class grafana,alerts output
```

箭头表示数据流向。监控程序主动探测 Faucet 并查询链上数据，Prometheus 定期从 `/metrics` 拉取结果。公网探测失败时，可对照内网健康状态判断是否需要优先检查公网入口。

| 数据来源 | 采集内容 | 周期 |
| --- | --- | ---: |
| Faucet Service | `/healthz` 健康检查 | 30 秒 |
| Faucet Service | `/api/stats` 队列快照（可选） | 15 秒 |
| 公网入口 | 首页、健康、配置、领取历史和详情 | 30 秒 |
| 公网入口 | 提交无效申请，检查参数校验 | 60 秒 |
| CKB RPC 与 Indexer | 创世块校验、区块高度和索引延迟 | 30 秒 |
| CKB Indexer | 两个发币钱包的 CKB 和 cWBTC 余额 | 60 秒 |

## Kubernetes 部署

在已有的 `ckb-faucet` 命名空间中部署。应用前请核对 [ConfigMap](deploy/configmap.yml) 中的公网域名、内网服务地址、节点地址和两个发币钱包的公开地址。

```bash
git clone https://github.com/jiangxianliang007/ckb-faucet-monitor.git
cd ckb-faucet-monitor
kubectl config current-context
kubectl apply -f deploy/configmap.yml -f deploy/deployment.yml -f deploy/service.yml
kubectl -n ckb-faucet rollout status deployment/ckb-faucet-monitor --timeout=300s
```

将 `PUBLIC_URL` 留空会关闭全部业务接口探测，内网仍保留健康检查和已配置的队列采集。如使用本地配置，请将命令中的 `deploy/configmap.yml` 替换为 `deploy/configmap.local.yml`。

仅修改 ConfigMap 时，执行以下命令让监控 Pod 加载新配置。

```bash
kubectl apply -f deploy/configmap.yml
kubectl -n ckb-faucet rollout restart deployment/ckb-faucet-monitor
kubectl -n ckb-faucet rollout status deployment/ckb-faucet-monitor --timeout=300s
```

### 验证采集

```bash
kubectl -n ckb-faucet port-forward svc/ckb-faucet-monitor 9108:9108
# 在另一终端查看
curl -fsS http://127.0.0.1:9108/metrics
```

监控服务的 `/healthz` 只检查进程是否响应。请在 `/metrics` 中查看 `ckb_faucet_collector_success` 和 `ckb_faucet_probe_success`，分别确认采集任务和接口探测是否成功。

## 接口探测

| route | 请求 | 成功判定 |
| --- | --- | --- |
| home | `GET /` | 200 HTML |
| health | `GET /healthz` | 200 且 status 为 ok |
| config | `GET /api/config` | 200，运行于 Pudge 测试网发币模式，启用 CKB 和 cWBTC |
| history | `GET /api/claims/history?limit=1` | 200，检查列表结构及记录字段 |
| lookup | `GET /api/claims/{id}` | 查询最近一条记录，检查 ID、资产及状态。无可用记录时请求 -1，预期 404 not_found |
| submit | `POST /api/claims` | 使用无效资产、空地址和零金额，预期 400 invalid_request |

**提交探测返回 400 属于预期结果。** 只有返回指定的无效资产错误才算通过。探测不会实际发币，也无法确认用户是否到账。

## 钱包与补款

钱包余额由 Indexer 独立查询，关闭队列采集后仍可使用余额告警。

| 发币钱包 | Grafana 面板 | 补款阈值 |
| --- | --- | ---: |
| CKB | CKB Balance | < 300,001 CKB |
| cWBTC | cWBTC Wallet CKB Balance | < 1,000 CKB |
| cWBTC | cWBTC Balance | < 10,000 cWBTC |

cWBTC 钱包需要同时持有代币和支付容量、手续费所需的 CKB。余额未扣除在途交易占用，适合用于补款提醒。

## 指标速查

指标统一使用 `ckb_faucet_` 前缀。钱包和资产标签取值为 `ckb` 或 `cwbtc`。

| 指标（省略前缀） | 含义 |
| --- | --- |
| `probe_success` · `probe_http_status` · `probe_duration_seconds` | 内外网接口的探测结果、HTTP 状态码及耗时 |
| `collector_success` · `collector_timestamp_seconds` | 采集任务的执行结果和最近一次完成时间 |
| `stats_enabled` · `stats_http_status` | 是否配置队列采集及成功解析快照时的 HTTP 状态码 |
| `requests` · `oldest_request_seconds` | 各资产在排队、组批和广播阶段的申请数量及最早申请自创建以来的时长 |
| `queue_snapshot_timestamp_seconds` | 队列快照生成时间。快照超过 60 秒视为失效 |
| `rpc_tip_height` · `indexer_tip_height` · `indexer_lag_blocks` | 节点高度、索引高度及索引落后的区块数 |

## Prometheus

### 采集配置

以下三种方式任选一种，避免重复采集。

- **Service 注解** 适用于已启用注解发现的 Prometheus，见 [Service](deploy/service.yml)。
- 使用 **静态目标** 时，将 [示例配置](prometheus/prometheus.yml) 中的任务合并到 `scrape_configs`。
- 使用 **Prometheus Operator** 时，安装对应 CRD 后，按集群选择器调整 [ServiceMonitor](deploy/servicemonitor.yml) 的标签和命名空间发现范围。

### 告警规则

将 [alerts.yml](prometheus/alerts.yml) 加入 `rule_files`，或将其中的 `groups` 放入 `PrometheusRule.spec`。全部告警均为 `warning`，条件连续满足 **5 分钟**后触发。

| 监控项 | 触发条件 |
| --- | --- |
| 服务与采集 | 监控指标消失、接口探测失败、采集任务失败或超过 150 秒未更新 |
| 请求排队 | 单个资产排队达到 100 笔，或最早申请已等待超过 15 分钟 |
| 组批与广播 | 申请创建已超过 15 分钟，仍处于 `batched` 或 `broadcast` |
| 钱包余额 | 低于对应的补款阈值 |
| 节点同步 | Indexer 落后超过 20 个区块，或 RPC 高度最近 15 分钟无变化且至少有 5 个样本 |

[alerts.test.yml](prometheus/alerts.test.yml) 供 promtool 测试使用。在仓库根目录执行以下命令可验证配置和规则。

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
