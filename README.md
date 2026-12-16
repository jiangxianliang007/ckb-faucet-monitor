# CKB Faucet Monitor

为 [ckb-faucet](https://github.com/RetricSu/ckb-faucet/tree/7990ede/faucet) 的 Pudge 双币模式提供 Prometheus 指标。只需 Python 标准库。镜像为 linux/amd64。

## 在现有 EKS 部署安装

假设 namespace 和 Deployment 均为 `ckb-faucet`，Pod 标签为 `app=ckb-faucet`，应用容器为 `faucet`。监控与应用共享 Pod，复用 `data` 卷和 `ckb-faucet-config` 中的 FAUCET_DB、FAUCET_PUDGE_RPC、FAUCET_PUDGE_INDEXER。应用仍独占原来的 ReadWriteOncePod PVC。监控以 UID 10001 只读挂载 /var/lib/faucet，无需钱包 Secret。

**修改 Pod 模板会重建 Faucet，单副本 Recreate 会短暂中断。** 确认 kubectl 上下文和节点架构后执行。

```bash
git clone https://github.com/jiangxianliang007/ckb-faucet-monitor.git
cd ckb-faucet-monitor
kubectl config current-context
bash deploy/install.sh
```

脚本从当前 Faucet 启动日志提取 ckb_wallet 与 cwbtc_wallet 的公开短地址，执行服务端 patch 预检，并用临时 Pod 验证 GHCR 拉取权限。临时 Pod 没有挂载业务卷。若出现 ImagePullBackOff，检查原 Deployment 的 imagePullSecrets 是否有此包的读取权限，或由包所有者调整可见性。脚本随后创建独立 ConfigMap、ClusterIP Service 并合并 sidecar。GitOps 管理的 Deployment 请同步合并 [补丁](deploy/sidecar.patch.yml) 到源清单，避免下次发布移除监控。

日志已轮转或需调整公网域名时，复制 `deploy/configmap.yml` 为 `deploy/configmap.local.yml`，填入两个以 ckt1 开头的 46 位标准单签短地址后运行脚本。PUBLIC_URL 置空可关闭公网探测。不要填写私钥。仅修改 ConfigMap 且补丁未变化时，需单独执行 `kubectl -n ckb-faucet rollout restart deployment/ckb-faucet` 刷新环境变量。轮换钱包时同步更新地址。

### 验证

```bash
kubectl -n ckb-faucet get pods -l app=ckb-faucet
kubectl -n ckb-faucet logs deploy/ckb-faucet -c faucet-monitor --tail=20
kubectl -n ckb-faucet port-forward svc/ckb-faucet-monitor 9108:9108
# 在另一个终端执行
curl -fsS http://127.0.0.1:9108/metrics
```

等一个采集周期后，collector_success 和 probe_success 应全部为 1，并看到 6 条 requests 和两个钱包的余额。监控 /healthz 仅表示 HTTP 进程存活。9108 只供内网采集，不要加到公网 Ingress。

## 指标

下表中的指标统一加 `ckb_faucet_` 前缀。

| 指标 | 标签 | 含义 |
| --- | --- | --- |
| probe_success / probe_http_status / probe_duration_seconds | target, route | 每 30 秒从 Pod 探测 local 和 public，记录结果、状态码和耗时 |
| requests / oldest_request_seconds | asset, state | 每 15 秒读一次 SQLite。分别统计 ckb、cwbtc 的 queued、batched、broadcast。年龄从申请创建时算起，空队列为 0 |
| ckb_balance | wallet | 每 60 秒按地址分页统计所有 live Cell 容量，单位 CKB，包含代币占用容量 |
| plain_ckb_balance | wallet | 无 type 且数据为空的 CKB 容量 |
| cwbtc_balance | wallet | 精确匹配 Pudge cWBTC type script，按小端 u128 解码，除以 10^8 |
| indexer_lag_blocks | 无 | RPC 高度减去 Indexer 高度，最低为 0。另检查 RPC 创世块 |
| collector_success / collector_timestamp_seconds | collector | 采集是否执行成功、最近完成时间。接口健康看 probe_success。余额及队列读取异常时移除对应数据，不报假零值 |

wallet 分别为 ckb 与 cwbtc。余额反映 Indexer 快照，未扣除未确认、在途占用、手续费等，不能直接当作可发放金额。SQLite 以 mode=ro 打开，需要能读取应用维护的 WAL 和 SHM 文件。若 queue 失败，检查路径、UID 和卷读权限。

### 接口判定

| route | 请求 | 正常结果 |
| --- | --- | --- |
| home | GET / | 200 HTML |
| health | GET /healthz | 200 且 status 为 ok |
| config | GET /api/config | 200，Pudge Testnet 实模式，启用两种资产 |
| lookup | GET /api/claims/-1 | 404 且 error 为 not_found，经过数据库查询 |
| submit | POST /api/claims | 发无效资产、空地址、零金额，预期 400 invalid_request |

提交探测不会创建正常申请，也不验证真实到账。Pod 直连时允许可信代理校验返回缺少 X-Forwarded-For，公网出现同一错误则告警。公网经 Cloudflare 访问，WAF 或限流可能影响探测。统计业务 4xx 时注意扣除主动探测流量。

## Prometheus

任选一种抓取方式，避免重复。已有 Service 注解发现的集群可沿用该方式。普通 Prometheus 合并 [抓取配置](deploy/prometheus.yml) 中的 job 到 scrape_configs，通过 rule_files 加载 [告警规则](deploy/alerts.yml)，检查配置后重载。Prometheus Operator 可按集群 selector 补齐 ServiceMonitor 的 labels 并执行 `kubectl apply -f deploy/servicemonitor.yml`，将 alerts.yml 的 groups 放入现有 PrometheusRule 的 spec。确认 Prometheus 可发现 ckb-faucet 命名空间。安装脚本不改 Prometheus。

默认告警覆盖采集丢失、接口异常、排队达到 100 笔或最早申请超过 5 分钟、组批或广播中的申请年龄超过 15 分钟、Indexer 落后 20 块。普通 CKB 低余额参考值为原生钱包 300001 CKB、代币钱包 1000 CKB，代币低余额参考值为 1000 cWBTC。上线前请按发放量调整。

```promql
sum by (asset) (ckb_faucet_requests{state="queued"})
max by (asset,state) (ckb_faucet_oldest_request_seconds)
ckb_faucet_probe_success == 0
ckb_faucet_plain_ckb_balance
ckb_faucet_cwbtc_balance{wallet="cwbtc"}
```

## 构建与移除

`python3 -m unittest -v` 运行测试。main 代码、测试、Dockerfile 或构建流程变更时 GitHub Actions 运行单元测试和只读容器冒烟测试，推送到 `ghcr.io/jiangxianliang007/ckb-faucet-monitor`，标签为 latest 和 sha-短提交号。升级时修改补丁中的镜像标签再运行安装脚本。

移除监控会重建 Pod，保留原业务卷、钱包和 Faucet 配置。

```bash
kubectl -n ckb-faucet patch deployment ckb-faucet --type=strategic --patch-file deploy/remove.patch.yml
kubectl -n ckb-faucet rollout status deployment/ckb-faucet
kubectl -n ckb-faucet delete -f deploy/service.yml -f deploy/configmap.yml --ignore-not-found
```

如果单独接入过 Prometheus，请同步移除抓取目标和规则。
