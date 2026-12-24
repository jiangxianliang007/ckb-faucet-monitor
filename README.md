# CKB Faucet Monitor

独立的 Prometheus exporter，通过 HTTP 获取 [Faucet](https://github.com/RetricSu/ckb-faucet) 状态，通过 CKB JSON-RPC 和 Indexer 查询双钱包链上余额。监控不读取 SQLite、PVC、私钥或 Faucet 日志。升级监控不重启 Faucet。

| 数据来源 | 指标 | 周期 |
| --- | --- | --- |
| Faucet Service 和公网域名 | 首页、健康、配置、领取历史与详情 | 30 秒 |
| Faucet Service 和公网域名 | 无效申请提交探测 | 60 秒 |
| CKB RPC 与 Indexer | 创世块检查、节点和索引高度差 | 30 秒 |
| Indexer get_cells | 两个钱包的 CKB 总量、普通 CKB 和 cWBTC | 60 秒 |
| 可选内网 GET /api/stats | 各资产队列、最早请求年龄 | 15 秒 |

已通过 [上游 v0.1.7](https://github.com/RetricSu/ckb-faucet/blob/v0.1.7/faucet/MONITORING.md) 模拟环境联调。安装前请先按下文配置队列 API。监控模板默认查询内网统计接口，Faucet 默认关闭该接口。暂不采集队列时将监控的 `STATS_URL` 设为 `""`。采集失败或快照过期时，监控会标记采集失败并停止输出对应数据，避免把未知状态显示为零。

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

填写 Faucet 启动时显示的两个公开 ckt 短地址，要求是 Pudge 标准单签短地址。PUBLIC_URL 留空可关闭公网探测。脚本仅创建或更新监控自己的 ConfigMap、Deployment 和 Service。修改本地配置后重新执行 `bash deploy/install.sh`。脚本根据配置文件摘要触发监控滚动更新。手动 apply 配置时需自行重启监控。

```bash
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

## 可选的队列 API

上游 v0.1.7 在原有 HTTP 端口提供 `GET /api/stats`，不需要新增 9090 端口。

1. 接口无认证。如果 ALB 转发全部路径，先在公网入口限制访问 `/api/stats`，包括能绕过 Cloudflare 直连的 ALB。
2. 在 **Faucet** 的 ConfigMap 中设置 `FAUCET_STATS_ENABLED: "true"`，更新后重启 Faucet。单副本重启可能短暂中断服务。
3. 在 **监控** 的 configmap.local.yml 中核对 `STATS_URL`。默认指向 `http://ckb-faucet.ckb-faucet.svc:3000/api/stats`。旧配置升级时请检查此项是否为空。
4. 等待快照刷新后，在监控的 /metrics 确认 `ckb_faucet_stats_enabled` 为 1，`ckb_faucet_collector_success{collector="queue"}` 和 `ckb_faucet_collector_success{collector="stats"}` 均为 1。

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
| cWBTC | cWBTC 代币 | 低于 1000 cWBTC |

低余额持续 3 分钟告警。请按日常发放量调整 deploy/alerts.yml。普通 CKB 不含代币 Cell 中的容量。余额未扣除在途占用、确认数、费用和找零，不能保证下一笔发放成功。采集失败单独告警。

| route | 请求 | 成功判定 |
| --- | --- | --- |
| home | GET / | 200 HTML |
| health | GET /healthz | 200 且 status 为 ok |
| config | GET /api/config | 200，Pudge Testnet 实模式，启用两种资产 |
| history | GET /api/claims/history?limit=1 | 200，检查列表结构及记录字段 |
| lookup | GET /api/claims/{id} | 查询最近一条记录，检查 ID、资产及状态。无可用记录时请求 -1，预期 404 not_found |
| submit | POST /api/claims | 使用无效资产、空地址和零金额，预期 400 invalid_request |

探测不实际领取，不验证真实到账。内网直连时允许可信代理校验返回缺少 X-Forwarded-For，公网出现相同错误则报失败。排查 4xx 时注意探测流量。公网探测会经过 WAF 和限流规则，需核对返回内容。

## Prometheus

任选一种服务发现方式。使用已有 Service 注解发现，或合并 [静态目标](deploy/prometheus.yml) 至 Prometheus scrape_configs。Prometheus Operator 可按集群 selector 补齐 [ServiceMonitor](deploy/servicemonitor.yml) 的标签，确认可以发现 ckb-faucet 命名空间。

[告警规则](deploy/alerts.yml) 通过 rule_files 加载，或将 groups 放入 PrometheusRule.spec。安装脚本不修改 Prometheus。默认示例阈值为排队 100 笔或 5 分钟、组批及广播中的申请年龄 15 分钟、Indexer 落后超过 20 块。另有节点高度 5 分钟无变化告警。余额阈值请按发放量调整。需要强制开启统计接口的环境，可额外对 `ckb_faucet_stats_enabled == 0` 告警。

## 构建

执行 `python3 -m unittest -v` 运行测试。主分支监控代码、测试、Dockerfile 或镜像流程变更时，GitHub Actions 运行测试并推送 ghcr.io/jiangxianliang007/ckb-faucet-monitor 的 latest 和 sha-短提交号。部署时固定使用已验证的镜像版本。上游联调在隔离的 local-mock 模式下禁用发送器并提交模拟申请。告警规则可在 deploy 目录执行 `promtool test rules alerts.test.yml` 验证。仅加载 alerts.yml 作为告警规则。
