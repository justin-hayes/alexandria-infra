# Talos trial report

Sanitized report for spec #237
([`docs/platform/talos-trial.md`](https://github.com/justin-hayes/alexandria-infra/blob/1e096ad20cd6a221572513b096f81b68688516cb/docs/platform/talos-trial.md)).
It records the
rebuild from the recovery bundle for #250 and the five conditions in ADR 0010
§3. It contains no secrets, Vault values, passphrases, tokens, kubeconfig or
`talosconfig` contents, generated machine configuration, or raw logs.

- Date: `2026-12-27T16:39:59Z` to `2026-12-27T16:47:21Z`
- Duration: `7m22s` from the step 1 memory check to the ten trial gates
- Source revisions: `alexandria-infra b59520234887b89d91dd4d2060b52499c475316c`; `alexandria-platform 0c8ba7661f9a09dab11e89f9587019b19ddf5feb`
- Component pin Talos: `1.15.0`
- Component pin Kubernetes: `1.36.8`
- Component pin `talosctl`: `1.15.0` (Linux amd64 SHA-256 `609de34d0484df86edd70c75b6718e5de7260f11ca7b55cd68bc629d8fccd8da`)
- Component pin Talos image: `https://factory.talos.dev/image/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba/v1.15.0/nocloud-amd64.qcow2` (SHA-256 `20b23aedc2f89b16011c378bcc0fdb3841d588d18a6b5eda933023bc76a38482`)
- Component pin Cilium: `1.20.6`
- Component pin Gateway API: `v1.6.3`
- Component pin local-path component: `0c8ba7661f9a09dab11e89f9587019b19ddf5feb` (`components/local-path-storage`)
- Component pin agnhost image: `registry.k8s.io/e2e-test-images/agnhost:2.53@sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85`
- Pod / Service CIDRs: `10.42.0.0/16` / `10.43.0.0/16`
- Trial LB-IPAM pool: `192.168.0.248` only
- Trial Nodes: `trial01` control plane `192.168.0.17`, `trial02` worker `192.168.0.18`, 2 cores, 3072 MiB, 32 GiB `scsi0` on `local-lvm`
- Trial configuration directory: `~/.config/alexandria/talos-trial/` (mode `0700`), files mode `0600`
- Trial API and kubeconfig context: `https://192.168.0.17:6443`, context `admin@talos-trial`
- Largest host memory use: the largest assigned memory observed was `60.00 GiB` of `62.23 GiB` total (`54.00 GiB` running VMs plus the trial's `6.00 GiB`); the smallest host available observed was `11.96 GiB` during a post-start observation in the earlier #249 run at `2026-12-27T15:37:07Z`. In this rebuild's step 1 check at `2026-12-27T16:39:59Z`, host available was `16.41 GiB`.
- Memory check results before each start: earlier #249 step 1 checks at `2026-12-27T14:04:11Z` (`12.15 GiB` available) and `2026-12-27T14:10:14Z` (`11.97 GiB` available) PASS; the #250 rebuild step 1 check at `2026-12-27T16:39:59Z` PASS. The rebuild check recorded 6 running VMs with `54.00 GiB` running maxmem plus the trial's `6.00 GiB` = `60.00 GiB` of `62.23 GiB` host total (at most 60), host available `16.41 GiB` (at least 8), `local-lvm` free `554.98 GiB` (at least 64), `local` content `vztmpl,import,iso,backup` with `79.55 GiB` available accepting Import, token permission for the image download and VM creation, and the trial addresses and pool outside the DHCP range and silent to ping and ARP (ARP `INCOMPLETE`). No stop/start cycle was run in #250; the thresholds were unchanged.
- Image space on `trial01`: `talosctl image list` recorded 11 unique image digests totalling `629.4 MB` (`0.59 GiB`), including Cilium `257 MB`, json-mock `102 MB`, cilium-envoy `92 MB`, agnhost `54 MB`, kube-apiserver `30 MB`, kube-controller-manager `27 MB`, hubble-relay `24 MB`, kube-scheduler `21 MB`, local-path-provisioner `15 MB`, alpine-curl `7.1 MB`, pause `321 kB`. `talosctl usage /var` reported `1,860,345,279 bytes` (`1.73 GiB`).
- Image space on `trial02`: `talosctl image list` recorded 11 unique image digests totalling `615.6 MB` (`0.57 GiB`), including Cilium `257 MB`, json-mock `102 MB`, cilium-envoy `92 MB`, agnhost `54 MB`, operator-generic `37 MB`, coredns `25 MB`, hubble-relay `24 MB`, local-path-provisioner `15 MB`, alpine-curl `7.1 MB`, busybox `2.2 MB`, pause `321 kB`. `talosctl usage /var` reported `1,677,491,277 bytes` (`1.56 GiB`).
- Recovery bundle used for rebuild: the verified recovery bundle (`10 files`) from the recovery share, restored into a fresh mode `0700` directory (`10 files`). The Vault files and the persistent `tofu/` and `tofu/external/` state and tfvars were installed mode `0600`; no `tofu/trial` state was installed, the restore directory was removed, and `git status --short` was empty.
- Removal: completed 2026-12-27 under #251. OpenTofu destroy removed the trial VMs and image; Proxmox lists no `trial01` or `trial02` VM and no nocloud image, and the trial addresses no longer answer. `vault_talos_trial_secrets` was removed from Ansible Vault, and `~/.config/alexandria/talos-trial/` including the original copy is gone. A new recovery bundle was created and verified (`10 files`; restores without `vault_talos_trial_secrets`); older bundles were retained per #251.

**Conditions (ADR 0010 §3)**

| Condition | Result | Reason or evidence |
| --- | --- | --- |
| 1. Both VMs rebuilt from empty using only committed code, declared secrets, and documented commands | PASS | The earlier attempt's VMs and downloaded image were destroyed with `tofu destroy` from the live trial state (3 resources destroyed); Proxmox API showed no trial VM or image and `192.168.0.17`/`192.168.0.18` were silent. `/home/justin/Code/alexandria-infra` was replaced with a clean clone at `b59520234887b89d91dd4d2060b52499c475316c` (`git status --short` empty). The verified recovery bundle restored the declared secrets and persistent state; trial state stayed empty. The step 1 memory check passed and `tofu plan` listed only `proxmox_download_file.talos_image` and both trial VM addresses; `tofu apply` created both VMs from empty with 2 cores, `3072 MiB`, `32 GiB`, and static addresses `192.168.0.17` (`trial01`) and `192.168.0.18` (`trial02`). Both playbooks, the ten gates, and the old-credential check ran from that clean clone with no manual Node changes. |
| 2. Cilium passes traffic between the two Nodes; cluster DNS answers; a denied connection is refused; a Gateway serves an `HTTPRoute` | PASS | First `talos-trial.yml` run exited 0 with `failed=0` (`ok=85 changed=28`); second exited 0 with `failed=0` (`ok=83 changed=21`), generated machine configuration files were unchanged (same mtime, size and SHA-256), and the etcd bootstrap task was skipped. The trial checks resolved a cross-Node Service name and received the server Pod's answer, refused an unknown Service name, answered before denial, refused after default-deny, admitted only the labelled first client after the allow policy while the second remained refused, got `192.168.0.248` on temporary Gateway `platform-gateway/shared`, answered `trial.test` from client Pods on both Nodes, returned 404 for `other.test` from both, and removed both temporary namespaces in `always`. All ten trial gates passed (table below). As in #249, the pinned Cilium 1.20.6 route probe uses the Gateway's generated Service frontend; the Gateway address assertion still requires `192.168.0.248` from the trial pool. |
| 3. A `local-path` StorageClass binds a 10 GiB and a 5 GiB claim and their data survives a Node restart | PASS | `talos-trial-storage.yml` exited 0 with `failed=0` (`ok=34 changed=12`). The pinned local-path component at `0c8ba7661f9a09dab11e89f9587019b19ddf5feb` was applied from the temporary checkout, the 10 GiB and 5 GiB claims bound on `local-path`, both 64 MiB random files had matching SHA-256 checksums before and after restarting `trial02`, and the temporary namespace, both recorded PersistentVolumes, and the temporary platform checkout were removed. As in #249, the playbook deletes and recreates the standalone storage Pod on the same claims after the restarted Node is Ready. |
| 4. The Node firewall refuses what `ufw` refuses and the Talos API answers only the Nodes and trusted control machine; `db01` probes time out | PASS | `node-firewall` PASS from the trusted control machine; all four `db01` probes timed out and none answered. |
| 5. A Node is rebuilt with Talos secrets restored from a recovery bundle and the old kubeconfig and `talosconfig` work | PASS | No new secrets were created; the rebuild used `vault_talos_trial_secrets` from the restored Vault in the verified bundle. `kubectl --kubeconfig ~/.config/alexandria/talos-trial/original/kubeconfig --context admin@talos-trial get nodes` listed two Ready Nodes (`trial01` and `trial02`, Kubernetes `v1.36.8`, Talos `v1.15.0`), and `talosctl --talosconfig ~/.config/alexandria/talos-trial/original/talosconfig --nodes 192.168.0.17 version` and the same command for `192.168.0.18` answered with Server Tag `v1.15.0`. |

**Trial gates**

| Gate | Result | Detail |
| --- | --- | --- |
| api-reachable | PASS | `/readyz` returned ok |
| nodes-ready | PASS | 2/2 Nodes Ready |
| gateway-crds | PASS | 7 standard CRDs at v1.6.3; no others |
| coredns-healthy | PASS | deployment/kube-system/coredns available with 1 ready replica |
| cilium-healthy | PASS | Cilium, Envoy, operator and Hubble Relay ready; datapath settings match; 2 Nodes covered |
| kube-proxy-replaced | PASS | cilium-config replaces kube-proxy and no kube-proxy DaemonSet exists |
| hubble-relay | PASS | hubble-relay ready; hubble-peer has 2/2 ready peers |
| legacy-datapath-absent | PASS | no Traefik, ServiceLB, Flannel or kube-proxy resources |
| cross-node-connectivity | PASS | cross-Node connectivity verified with Cilium 1.20.6 at 2026-12-27T16:44:04Z; current Cilium agent health and endpoints are ready |
| node-firewall | PASS | trusted control machine checks passed; forbidden ports did not answer |

- Gate report written by `verify_platform.py --cluster trial --report docs/evidence/platform/`: `docs/evidence/platform/20261227T164654Z-gates.md` (gate selection only, no verdict requested).

**Final verdicts and basis**

- Trial result: PASS; all five ADR 0010 §3 conditions passed for the historical trial revision `b59520234887b89d91dd4d2060b52499c475316c`.
- #63 basis: Talos, because all five conditions passed.
- Review: Spec reviewer, 2026-12-27 (before removal).
- Live cluster: `PlatformReady` granted on context `k3s-ansible` at `2026-12-27T16:49:08Z` (`verify_platform.py --verdict PlatformReady --context k3s-ansible`, exit 0).
- Removal: completed 2026-12-27 under #251; #63 comment follows after merge.

**Limitations**

- Live trial proof was at `b59520234887b89d91dd4d2060b52499c475316c`. After the trial, merging main (`c506dc2`) made the trial's `cilium-healthy` gate also require the Gateway ALPN/appProtocol Cilium settings added by #187. That final gate contract is covered by unit tests and fixtures only and was not exercised live. All five conditions PASS for the historical trial revision; no trial rerun was performed (user decided to record the limitation).
- The earlier #249 recreates lacked separately recorded pre-start memory checks. No contemporaneous evidence exists for those checks; the #250 rebuild memory check passed.
- Review follow-up: the Proxmox per-VM NIC firewall was added to `tofu/modules/talos-vm` after the trial was removed, to restrict first-boot maintenance API ingress to allowed sources. The Proxmox datacenter firewall must be enabled as a host prerequisite. The module change is covered by module tests but was not live-verified.

**Notes**

- The rebuild used merged corrections: `6aa01c3` (`TF_VAR_proxmox_endpoint` in the runbook), `73f9a80` (Helm 3 requirement; rebuild used Helm 3.22.2), and `7cac7d4`/`16c931e` (Cilium LB-IPAM CRD create and Established waits). No new secrets were created.
- Second `talos-trial.yml` run: generated machine configuration files were not rewritten and etcd bootstrap was skipped; the authenticated `apply-config` task is reported `changed` by Ansible because Talos returns its mode-details line for unchanged configuration, as observed in #249.
- Earlier #249 run deviations were recorded in the #249 draft: attempt 1 stopped at step 3 on then-missing token permission (`Sys.AccessNetwork`) before any VM was created; later fixes were applied by commit and VM rebuild, never by hand on a Node; two #249 recreates lacked a separately recorded pre-start memory check, and #250 did not repeat that deviation.
