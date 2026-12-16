# CKB Faucet Monitor

独立的 Prometheus exporter，通过 HTTP 获取 [Faucet](https://github.com/RetricSu/ckb-faucet) 状态，通过 CKB JSON-RPC 和 Indexer 查询双钱包链上余额。监控不读取 SQLite、PVC、私钥或 Faucet 日志。升级监控不重启 Faucet。

| 数据来源 | 指标 | 周期 |
| --- | --- | --- |
| Faucet Service 和公网域名 | 首页、健康、配置、申请查询及无效提交探测 | 30 秒 |
| CKB RPC 与 Indexer | 创世块检查、节点和索引高度差 | 30 秒 |
| Indexer get_cells | 两个钱包的 CKB 总量、普通 CKB 和 cWBTC | 60 秒 |
| 可选内网 GET /api/stats | 各资产队列、最早请求年龄、Sender 是否启用、可用库存 | 15 秒，库存由 Faucet 每次盘点后间隔 60 秒刷新 |

原版 Faucet 缺少全局统计 API。默认 STATS_URL 为空，stats_enabled 为 0，不生成队列和可用库存指标。启用后，如果接口故障或快照过期，collector_success 为 0，对应数据停止输出，避免误报为零。设置了错误的接口地址时请检查采集失败告警。

## K8s 安装

在已存在的 ckb-faucet 命名空间部署一个 linux/amd64 Pod。使用原有 ghcr-registry 拉取凭据，确保可读取包。若未配置该凭据且 GHCR 包公开，可删除 imagePullSecrets。

```bash
git clone https://github.com/jiangxianliang007/ckb-faucet-monitor.git
cd ckb-faucet-monitor
cp deploy/configmap.yml deploy/configmap.local.yml
# 填写 CKB_ADDRESS、CWBTC_ADDRESS，核对内部 Service、PUBLIC_URL 和节点地址
vi deploy/configmap.local.yml
kubectl config current-context
bash deploy/install.sh
```

填写 Faucet 启动时显示的两个公开 ckt 短地址，要求是 Pudge 标准单签短地址。PUBLIC_URL 留空可关闭公网探测。脚本仅创建或更新监控自己的 ConfigMap、Deployment 和 Service。也可依次 kubectl apply 这三个文件。修改环境变量后需要重启监控。

```bash
kubectl apply -f deploy/configmap.local.yml
kubectl -n ckb-faucet rollout restart deployment/ckb-faucet-monitor
kubectl -n ckb-faucet rollout status deployment/ckb-faucet-monitor
kubectl -n ckb-faucet port-forward svc/ckb-faucet-monitor 9108:9108
# 在另一终端查看
curl -fsS http://127.0.0.1:9108/metrics
```

9108 端口只供内网抓取，/healthz 仅表示监控进程可响应。通过 collector_success 和 probe_success 判断采集及各接口状态。

### 从旧 sidecar 迁移

如果曾部署 sha-1ee88a5，先安装并验证新 Deployment。Service 会切到独立 Pod。确认所需指标可用后再从原始 Faucet 清单移除旧 sidecar，或执行下列命令。**仅移除旧 sidecar 时需要重建 Faucet Pod，Recreate 单副本有短暂中断。** 未安装过旧版则跳过。

```bash
kubectl -n ckb-faucet patch deployment ckb-faucet --type=strategic --patch-file deploy/remove.patch.yml
```

## 可选的队列及库存 API

[配套 Faucet 功能分支](https://github.com/jiangxianliang007/ckb-faucet/tree/feat/monitor-stats-api) 增加独立监听端口。原版镜像仅添加环境变量不会提供该接口。升级 Faucet 前先确认新镜像包含该功能。默认关闭。

1. 在支持该功能的 Faucet 的 ConfigMap 中添加 `FAUCET_STATS_ADDR: "0.0.0.0:9090"` 并重建 Faucet Pod。
2. `kubectl apply -f deploy/stats-service.yml`，确认原业务 Pod 的标签为 app=ckb-faucet。
3. 在监控的 configmap.local.yml 设置 `STATS_URL: "http://ckb-faucet-stats.ckb-faucet.svc:9090/api/stats"`。应用配置并重启监控。
4. 等待盘点，核对 stats_enabled 为 1，queue、inventory_ckb、inventory_cwbtc 的 collector_success 都为 1。首次刷新前可能暂时不可用。

内网统计接口无认证，返回汇总库存和请求状态。请通过集群网络策略或防火墙限制访问 9090 的来源，不要接入 ALB。ClusterIP 本身不限制其他 Pod 访问。不要把 STATS_URL 指向公共域名。

## 指标

统一前缀为 `ckb_faucet_`。wallet 与 asset 均为 ckb 或 cwbtc。

| 指标 | 含义 |
| --- | --- |
| probe_success / probe_http_status / probe_duration_seconds | 按 target 和 route 区分内网及公网探测结果、状态码和耗时 |
| collector_success / collector_timestamp_seconds | 每个采集任务的执行结果与完成时间。HTTP 可用性看 probe_success |
| ckb_balance / plain_ckb_balance | 每钱包的总容量、无 type 且数据为空的容量，单位 CKB |
| cwbtc_balance | 匹配 Pudge cWBTC type script 的余额，16 字节小端，经 10^8 换算 |
| indexer_lag_blocks | 节点相对 Indexer 领先的块数 |
| stats_enabled / sender_enabled | 是否配置统计接口、Faucet 启动时是否启用发送器。后者不代表发送器当前正常运行 |
| requests / oldest_request_seconds | 按资产和 queued、batched、broadcast 分组的申请数、从最早申请创建到现在的秒数 |
| queue_snapshot_timestamp_seconds / inventory_snapshot_timestamp_seconds | 快照时刻，队列超过 60 秒或库存超过 180 秒视为失效 |
| available_ckb_balance / available_plain_ckb_balance | 通过 Faucet 库存筛选的 CKB 容量及其中普通 Cell 的容量。前者包含代币 Cell 占用容量 |
| available_cwbtc_balance | Faucet 判定可用的 cWBTC 数量 |
| available_cells / unconfirmed_cells / in_flight_cells | 可用、未达到确认数和在途占用的 Cell 数量 |
| max_fundable_queued_claims | 当前候选批次可满足的排队笔数，受输入和找零等限制 |

链上总量未扣除在途占用、确认数、费用和找零。库存接口按 Faucet 自身钱包统计，请确保配置的公开地址与实际钱包一致。

| route | 请求 | 成功判定 |
| --- | --- | --- |
| home | GET / | 200 HTML |
| health | GET /healthz | 200 且 status 为 ok |
| config | GET /api/config | 200，Pudge Testnet 实模式，启用两种资产 |
| lookup | GET /api/claims/-1 | 404 且 error 为 not_found |
| submit | POST /api/claims | 使用无效资产、空地址和零金额，预期 400 invalid_request |

探测不实际领取，不验证真实到账。内网直连时允许可信代理校验返回缺少 X-Forwarded-For，公网出现相同错误则报失败。排查 4xx 时注意探测流量。

## Prometheus

任选一种服务发现方式。使用已有 Service 注解发现，或合并 [静态目标](deploy/prometheus.yml) 至 Prometheus scrape_configs。Prometheus Operator 可按集群 selector 补齐 [ServiceMonitor](deploy/servicemonitor.yml) 的标签，确认可以发现 ckb-faucet 命名空间。

[告警规则](deploy/alerts.yml) 通过 rule_files 加载，或将 groups 放入 PrometheusRule.spec。安装脚本不修改 Prometheus。默认示例阈值为排队 100 笔或 5 分钟、组批及广播中的申请年龄 15 分钟、Indexer 落后 20 块。余额阈值请按发放量调整。需要强制开启统计接口的环境，可额外对 `ckb_faucet_stats_enabled == 0` 告警。

## 构建

执行 `python3 -m unittest -v` 运行测试。主分支监控代码、测试、Dockerfile 或镜像流程变更时，GitHub Actions 运行测试并推送 ghcr.io/jiangxianliang007/ckb-faucet-monitor 的 latest 和 sha-短提交号。部署时固定使用已验证的镜像版本。可选的 Rust 接口测试单独运行。
