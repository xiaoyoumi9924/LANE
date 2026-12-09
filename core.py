"""Application-level selection and per-connection evidence. No network or file IO."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
import re
import secrets
from threading import RLock
import time

from adapter import AdapterError


APPS = ("Codex", "Antigravity")
PREVIEW_SECONDS = 90


_FRAC_RE = re.compile(r"\.(\d+)")


def _start(connection):
    try:
        raw = connection["start"].strip()
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        raw = _FRAC_RE.sub(lambda m: "." + (m.group(1) + "000000")[:6], raw, count=1)
        stamp = datetime.fromisoformat(raw)
        return stamp.timestamp() if stamp.tzinfo else 0
    except (KeyError, ValueError, AttributeError, TypeError, OverflowError):
        return 0


def _active_connections(snapshot):
    return [item for item in snapshot.get("connections", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
            and isinstance(item.get("metadata"), dict)]


def _owner(metadata, bindings):
    path = metadata.get("processPath")
    name = metadata.get("process")
    inbound_name = metadata.get("inboundName")
    if path is not None and not isinstance(path, str):
        return None
    if name is not None and not isinstance(name, str):
        return None
    candidates = []
    for app, binding in bindings.items():
        # A known path is stronger than a basename shared by unrelated binaries.
        names_cf = {n.casefold() for n in binding.get("names", []) if isinstance(n, str)}
        if path:
            matches = path in binding.get("paths", []) or path in binding.get("recognizedPaths", [])
            if not matches and binding.get("legacy") and name and name.casefold() in names_cf:
                matches = ("/" + app + ".app/contents/").casefold() in path.casefold()
        else:
            matches = bool(name and name.casefold() in names_cf)
        if matches:
            candidates.append(app)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates and isinstance(inbound_name, str) and inbound_name:
        in_candidates = [app for app, binding in bindings.items()
                         if inbound_name in binding.get("inNames", [])]
        if len(in_candidates) == 1:
            return in_candidates[0]
    return None


def _preempting_rule(snapshot, group, limit_rule, evidence, first_rule=None):
    if (type(limit_rule) is not int or limit_rule <= 1 or not isinstance(evidence, dict)
            or group in (evidence.get("chains") or []) or not evidence.get("rule")):
        return None
    target_kind = _rule_type(evidence["rule"])
    target_payload = str(evidence.get("rulePayload", ""))
    chains = evidence.get("chains") or []
    for index, rule in enumerate(snapshot.get("rules", []), 1):
        if index >= limit_rule:
            break
        if not isinstance(rule, dict):
            continue
        extra = rule.get("extra")
        if isinstance(extra, dict) and extra.get("disabled"):
            continue
        proxy = rule.get("proxy")
        if (_rule_type(rule.get("type")) == target_kind
                and str(rule.get("payload", "")) == target_payload
                and proxy != group
                and (not chains or proxy in chains)):
            before_index = first_rule if (type(first_rule) is int and first_rule > index) else limit_rule
            return {
                "index": index,
                "rule": rule.get("type", ""),
                "payload": rule.get("payload", ""),
                "proxy": proxy or "",
                "beforeIndex": before_index,
            }
    return None


def _rule_type(rule):
    return str(rule).replace("-", "").lower()


def _resource(name, proxy):
    kind, members = proxy.get("type"), proxy.get("all")
    result = dict(name=name, type=kind if isinstance(kind, str) else "", group=isinstance(members, list))
    provider = proxy.get("provider-name")
    if isinstance(provider, str) and provider:
        result["provider"] = provider
    if "provider-sources" in proxy:
        result["providerSources"] = proxy["provider-sources"]
    if result["group"]:
        current = proxy.get("now")
        result.update(memberCount=len(members), current=current if isinstance(current, str) and current in members else None)
    for field in ("udp", "alive"):
        if isinstance(proxy.get(field), bool):
            result[field] = proxy[field]
    history = proxy.get("history")
    entry = history[-1] if isinstance(history, list) and history else None
    if isinstance(entry, dict):
        delay, stamp = entry.get("delay"), entry.get("time")
        if type(delay) is int and delay >= 0 and isinstance(stamp, str):
            result["lastDelay"] = {"ms": delay, "time": stamp}
    return result


def _udp_reason(snapshot, group, selected, record, leaf):
    proxies = snapshot["proxies"]
    if record["network"] != "udp" or proxies.get(selected, {}).get("udp") is not False:
        return ""
    leaf_udp = True if leaf == "DIRECT" else bool(proxies.get(leaf, {}).get("udp"))
    if "all" in proxies.get(selected, {}) or not leaf_udp:
        return ""
    chains = record.get("chains") or []
    # Prove a simple ordered path. Complex rule sets remain unattributed.
    skipped = False
    for rule in snapshot["rules"]:
        if not isinstance(rule, dict):
            return ""
        extra = rule.get("extra") or {}
        if not isinstance(extra, dict):
            return ""
        if extra.get("disabled"):
            continue
        if any(value for key, value in extra.items() if key != "disabled"):
            return ""
        kind = _rule_type(rule.get("type"))
        payload = rule.get("payload", "")
        if kind in ("processpath", "processname"):
            value = record["processPath"] if kind == "processpath" else record["process"]
            if not value:
                return ""
            if kind == "processname":
                if not isinstance(payload, str) or value.casefold() != payload.casefold():
                    continue
            elif value != payload:
                continue
        elif kind == "inname":
            inbound = record.get("inboundName", "")
            if not inbound:
                return ""
            if inbound != payload:
                continue
        elif kind == "network" and str(payload).lower() in ("tcp", "udp"):
            if str(payload).lower() != "udp":
                continue
        elif kind != "match":
            return ""
        if not skipped and rule.get("proxy") == group:
            skipped = True
            continue
        if (skipped and kind == _rule_type(record["rule"])
                and payload == record["rulePayload"]
                and (rule.get("proxy") == leaf or rule.get("proxy") in chains)):
            return "UDP 命中后续规则"
        return ""
    return ""


class Panel:
    def __init__(self, adapter, mock=False):
        self.adapter = adapter
        self.mock = mock
        self.lock = RLock()
        self._mutation_epoch = 0
        self._snapshot_seq = 0
        self._last_applied_seq = 0
        self.traffic_source = secrets.token_hex(8)
        now = time.time()
        self.since = {app: now for app in getattr(adapter, "app_specs", APPS)}
        self.seen = {}
        self.recent = {}
        self.samples = {}
        self._last_routing = None
        self.pending = None
        self.previous = None
        self.history = deque(maxlen=8)
        if hasattr(adapter, "set_observer"):
            adapter.set_observer(self.observe_connections)

    def _record(self, action, outcome, changes, detail=""):
        self.history.appendleft(dict(action=action, outcome=outcome, changes=changes,
                                     when=datetime.now(timezone.utc).isoformat(), detail=detail))

    def _reset(self, app):
        self.since[app] = time.time()
        self.recent.pop(app, None)
        self.samples.pop(app, None)

    def drop_app(self, app):
        with self.lock:
            self.since.pop(app, None)
            self.seen.pop(app, None)
            self.recent.pop(app, None)
            self.samples.pop(app, None)
            self._last_routing = None

    def invalidate_routing(self):
        with self.lock:
            self._last_routing = None
            self._mutation_epoch += 1

    def _ingest_connections(self, snapshot):
        groups = snapshot["bindings"]
        proxies = snapshot["proxies"]
        candidates = {app: [] for app in groups}
        stale_map = {app: [] for app in groups}
        traffic_map = {app: {"activeCount": 0, "uploadBytes": 0, "downloadBytes": 0, "hosts": {}} for app in groups}
        unattributed_map = {}
        system_groups = {binding.get("group"): app for app, binding in groups.items()
                         if binding.get("system") and binding.get("valid")}
        for connection in snapshot.get("connections", []):
            if not isinstance(connection, dict) or not connection.get("id"):
                continue
            metadata = connection.get("metadata")
            if not isinstance(metadata, dict):
                continue
            stamp = _start(connection)
            if not stamp:
                continue
            chain = connection.get("chains") or []
            if not isinstance(chain, list) or not all(isinstance(hop, str) for hop in chain):
                chain = []
            app = _owner(metadata, groups)
            if app:
                candidates[app].append((connection, metadata, stamp, chain))
            elif not (system_groups and _rule_type(connection.get("rule")) == "match"
                      and any(hop in system_groups for hop in chain)):
                proc_path = metadata.get("processPath") if isinstance(metadata.get("processPath"), str) else ""
                proc_name = metadata.get("process") if isinstance(metadata.get("process"), str) else ""
                if proc_path or proc_name:
                    key = (proc_path, proc_name)
                    host = metadata.get("host") or metadata.get("destinationIP")
                    host = host if isinstance(host, str) else ""
                    item = unattributed_map.get(key)
                    if item is None:
                        unattributed_map[key] = {
                            "processPath": proc_path,
                            "process": proc_name,
                            "count": 1,
                            "lastStamp": stamp,
                            "lastStart": connection.get("start", ""),
                            "lastRule": " · ".join(x for x in (connection.get("rule", ""), connection.get("rulePayload", "")) if x),
                            "lastProxy": chain[0] if chain else "",
                            "sampleDestination": host,
                        }
                    else:
                        item["count"] += 1
                        if stamp >= item["lastStamp"]:
                            item["lastStamp"] = stamp
                            item["lastStart"] = connection.get("start", "")
                            item["lastRule"] = " · ".join(x for x in (connection.get("rule", ""), connection.get("rulePayload", "")) if x)
                            item["lastProxy"] = chain[0] if chain else ""
                            if host:
                                item["sampleDestination"] = host
            if system_groups and _rule_type(connection.get("rule")) == "match":
                for target in {system_groups[hop] for hop in chain if hop in system_groups}:
                    candidates[target].append((connection, metadata, stamp, chain))
        for app, binding in groups.items():
            if app not in self.since:
                self.since[app] = time.time()
            group = binding.get("group")
            proxy = proxies.get(group, {})
            selected = proxy.get("now")
            valid = bool(binding.get("valid"))
            process_mode = None if binding.get("system") else snapshot.get("processMode")
            signature = (group, selected, valid, process_mode, tuple(binding.get("paths", [])),
                         tuple(binding.get("names", [])), tuple(binding.get("inNames", [])),
                         tuple(binding.get("recognizedPaths", [])),
                         binding.get("firstRule"), binding.get("lastRule"), binding.get("earlierMatch"))
            if app in self.seen and self.seen[app] != signature:
                self._reset(app)
            self.seen[app] = signature
            t_bucket = traffic_map[app]
            for connection, metadata, stamp, chain in candidates[app]:
                host = metadata.get("host") or metadata.get("destinationIP")
                dest = host if isinstance(host, str) else ""
                t_bucket["activeCount"] += 1
                up = connection.get("upload")
                down = connection.get("download")
                if type(up) is int and up >= 0:
                    t_bucket["uploadBytes"] += up
                if type(down) is int and down >= 0:
                    t_bucket["downloadBytes"] += down
                if dest:
                    h_entry = t_bucket["hosts"].setdefault(dest, {"count": 0, "nodes": set()})
                    h_entry["count"] += 1
                    if chain:
                        h_entry["nodes"].add(chain[0])
                if not valid:
                    continue
                if stamp <= self.since[app]:
                    stale_map[app].append({
                        "id": connection.get("id", ""),
                        "start": connection.get("start", ""),
                        "destination": dest,
                        "network": metadata.get("network", ""),
                        "process": metadata.get("process", ""),
                        "processPath": metadata.get("processPath", ""),
                    })
                    continue
                leaf = chain[0] if chain else None
                known = proxies.get(leaf)
                node = leaf if ((known is not None and "all" not in known)
                                or leaf in ("DIRECT", "REJECT")) else None
                evidence = {key: connection.get(key, "") for key in
                            ("id", "start", "rule", "rulePayload")}
                evidence.update(chains=chain, group=group, **{
                    key: metadata.get(key, "") for key in ("processPath", "process", "network", "inboundName")
                })
                if dest:
                    evidence["destination"] = dest
                evidence["note"] = _udp_reason(snapshot, group, selected, evidence, node)
                status = "未验证"
                if node:
                    # Mihomo orders chains from the concrete proxy outward.
                    # For a nested strategy, look for its hop below our selector.
                    target = proxies.get(selected, {})
                    matched = selected == node
                    if "all" in target:
                        matched = group in chain and selected in chain[:chain.index(group)]
                    if evidence.get("rule") == "Bypass" and node == "DIRECT" and group in chain:
                        status = "一致"
                        if not evidence["note"]:
                            evidence["note"] = f"命中不代理列表（{evidence.get('rulePayload', '')}），已按配置直连"
                    else:
                        status = "一致" if group in chain and matched else "不一致"
                rule_limit = binding.get("lastRule") or binding.get("firstRule")
                if status == "不一致" and evidence.get("processPath"):
                    proc_path = evidence["processPath"]
                    for r_idx, r_item in enumerate(snapshot.get("rules", []), 1):
                        if not isinstance(r_item, dict):
                            continue
                        r_extra = r_item.get("extra")
                        if isinstance(r_extra, dict) and r_extra.get("disabled"):
                            continue
                        if (_rule_type(r_item.get("type")) == "processpath"
                                and r_item.get("payload") == proc_path
                                and r_item.get("proxy") == group):
                            rule_limit = r_idx
                            break
                preempted = (_preempting_rule(snapshot, group, rule_limit, evidence, binding.get("firstRule"))
                             if status == "不一致" else None)
                if preempted:
                    evidence["preemptedBy"] = preempted
                bucket = self.samples.setdefault(app, {})
                sample_entry = {
                    "id": evidence["id"],
                    "start": evidence["start"],
                    "stamp": stamp,
                    "network": evidence.get("network", ""),
                    "destination": dest,
                    "process": evidence.get("process", ""),
                    "processPath": evidence.get("processPath", ""),
                    "node": node,
                    "status": status,
                    "rule": evidence.get("rule", ""),
                    "rulePayload": evidence.get("rulePayload", ""),
                    "chains": chain,
                    "note": evidence.get("note", ""),
                }
                if preempted:
                    sample_entry["preemptedBy"] = preempted
                bucket[evidence["id"]] = sample_entry
                if len(bucket) > 10:
                    sorted_ids = [k for k, _ in sorted(bucket.items(), key=lambda kv: kv[1]["stamp"], reverse=True)[:10]]
                    self.samples[app] = {k: bucket[k] for k in sorted_ids}
                previous = self.recent.get(app)
                if not previous or stamp >= previous[0]:
                    self.recent[app] = (stamp, node, status, evidence)
        unattributed = sorted(unattributed_map.values(), key=lambda x: (-x["lastStamp"], x["processPath"], x["process"]))[:30]
        for item in unattributed:
            item.pop("lastStamp", None)
        return stale_map, unattributed, traffic_map

    def observe_connections(self, connections, still_valid=None):
        if not isinstance(connections, list):
            return
        with self.lock:
            if still_valid is not None and not still_valid():
                return
            if not self._last_routing:
                return
            snapshot = {**self._last_routing, "connections": connections}
            self._ingest_connections(snapshot)

    def _state(self, snapshot):
        groups = snapshot["bindings"]
        proxies = snapshot["proxies"]
        for store in (self.since, self.seen, self.recent, self.samples):
            for obsolete in list(store):
                if obsolete not in groups:
                    store.pop(obsolete, None)
        self._last_routing = {
            "bindings": groups,
            "proxies": proxies,
            "rules": snapshot.get("rules", []),
            "processMode": snapshot.get("processMode"),
            "kernel": snapshot.get("kernel"),
        }
        stale_map, unattributed, traffic_map = self._ingest_connections(snapshot)
        rows = []
        kernel = snapshot.get("kernel")
        global_proxy = proxies.get("GLOBAL", {})
        if isinstance(kernel, dict) and str(kernel.get("mode", "")).lower() == "global":
            choices = global_proxy.get("all")
            selected = global_proxy.get("now")
            if global_proxy.get("type") == "Selector" and isinstance(choices, list) and selected in choices:
                kernel = {**kernel, "globalProxy": {"selected": selected,
                                                   "options": [name for name in choices if isinstance(name, str)]}}
        for app, binding in groups.items():
            group = binding.get("group")
            proxy = proxies.get(group, {})
            selected = proxy.get("now")
            valid = bool(binding.get("valid"))
            process_mode = None if binding.get("system") else snapshot.get("processMode")
            options = list(proxy.get("all", [])) if valid else []
            _, node, status, evidence = self.recent.get(app, (0, None, "未验证", None))
            evidence_reason = ("binding" if not valid else "waiting" if evidence is None
                               else "unknown" if node is None else "observed")
            app_samples = sorted(self.samples.get(app, {}).values(), key=lambda s: s["stamp"], reverse=True)[:8]
            sample_list = [{k: v for k, v in s.items() if k != "stamp"} for s in app_samples]
            consistent_n = sum(1 for s in sample_list if s["status"] == "一致")
            inconsistent_n = sum(1 for s in sample_list if s["status"] == "不一致")
            stale_list = sorted(stale_map.get(app, []), key=lambda s: s.get("start", ""), reverse=True)
            raw_traffic = traffic_map.get(app, {})
            top_hosts = [
                {"host": host, "count": info["count"], "nodes": sorted(info["nodes"])}
                for host, info in sorted(raw_traffic.get("hosts", {}).items(),
                                         key=lambda kv: (-kv[1]["count"], kv[0]))[:6]
            ]
            traffic = {
                "activeCount": raw_traffic.get("activeCount", 0),
                "uploadBytes": raw_traffic.get("uploadBytes", 0),
                "downloadBytes": raw_traffic.get("downloadBytes", 0),
                "topHosts": top_hosts,
            }
            check = dict(
                firstRule=binding.get("firstRule"),
                ruleCount=binding.get("ruleCount", 0),
                earlierMatch=binding.get("earlierMatch"),
                preemptedBy=(evidence or {}).get("preemptedBy"),
                identifiedPaths=len(binding.get("recognizedPaths", [])),
                coveredPaths=len(set(binding.get("paths", []))),
                inNameCount=len(binding.get("inNames", [])),
                processMode=process_mode,
                sampleCount=len(sample_list),
                inconsistentSamples=inconsistent_n,
                mixedSamples=bool(consistent_n and inconsistent_n),
                tunEnable=None if binding.get("system") or not isinstance(kernel, dict) else kernel.get("tunEnable"),
            )
            rows.append(dict(app=app, label=binding.get("label", app), system=bool(binding.get("system")),
                             group=group, selected=selected if valid else None,
                             options=options, node=node, status=status, evidence=evidence,
                             evidenceReason=evidence_reason, check=check,
                             samples=sample_list,
                             traffic=traffic,
                             staleCount=len(stale_list),
                             staleConnections=stale_list[:20],
                             valid=valid, reason=binding.get("reason", "")))
        resources = [_resource(name, proxy) for name, proxy in proxies.items() if name != "GLOBAL"]
        direct = self.adapter.direct_info() if hasattr(self.adapter, "direct_info") else None
        return dict(apps=rows, resources=resources, canUndo=self.previous is not None,
                    undoChanges=self._inverse(), history=list(self.history), mock=self.mock,
                    kernel=kernel, unattributed=unattributed, direct=direct,
                    trafficSource=self.traffic_source,
                    activeConnectionCount=len(_active_connections(snapshot)))

    def _inverse(self):
        return [{**change, "from": change["to"], "to": change["from"]}
                for change in reversed(self.previous or [])]

    def _routing_snapshot(self):
        if hasattr(self.adapter, "routing_snapshot"):
            return self.adapter.routing_snapshot()
        return self.adapter.snapshot()

    def _proxies_snapshot(self):
        if hasattr(self.adapter, "get_proxies"):
            return self.adapter.get_proxies()
        return self._routing_snapshot()["proxies"]

    def _close_ids(self, ids):
        unique = list(dict.fromkeys(ids))
        if not unique:
            return 0, 0, 0
        def close_one(connection_id):
            try:
                return self.adapter.close_connection(connection_id) != 0
            except Exception:
                return None
        if self.mock or len(unique) < 2:
            results = [close_one(connection_id) for connection_id in unique]
        else:
            with ThreadPoolExecutor(max_workers=min(len(unique), 6)) as pool:
                results = list(pool.map(close_one, unique))
        closed = results.count(True)
        failed = results.count(None)
        gone = len(unique) - closed - failed
        return closed, failed, gone

    def state(self):
        with self.lock:
            epoch = self._mutation_epoch
            self._snapshot_seq += 1
            seq = self._snapshot_seq
        snapshot = self.adapter.snapshot()
        with self.lock:
            if self._mutation_epoch != epoch or seq < self._last_applied_seq:
                self._snapshot_seq += 1
                seq = self._snapshot_seq
                snapshot = self.adapter.snapshot()
            self._last_applied_seq = max(self._last_applied_seq, seq)
            return self._state(snapshot)

    def traffic_summary(self):
        return {**self.adapter.traffic_snapshot(), "source": self.traffic_source}

    def switch_proxy_mode(self, mode, expected):
        with self.lock:
            self.pending = None
            self.adapter.set_proxy_mode(mode, expected)
            self._mutation_epoch += 1
            # A mode switch changes which rules are consulted for new connections.
            self.previous = None
            for app in self.since:
                self._reset(app)
            snapshot = self.adapter.snapshot()
            if str(snapshot.get("kernel", {}).get("mode", "")).lower() != mode:
                raise ValueError("切换后未能确认代理模式，请重新读取。")
            return self._state(snapshot)

    def switch_global_proxy(self, node, expected):
        with self.lock:
            self.adapter.set_global_proxy(node, expected)
            self._mutation_epoch += 1
            state = self._state(self.adapter.snapshot())
            if (state.get("kernel") or {}).get("globalProxy", {}).get("selected") != node:
                raise ValueError("切换后未能回读全局出口，请刷新。")
            return state

    def switch_tun(self, enabled, expected):
        with self.lock:
            self.adapter.set_tun_enabled(enabled, expected)
            self._mutation_epoch += 1
            snapshot = self.adapter.snapshot()
            if (snapshot.get("kernel") or {}).get("tunEnable") is not enabled:
                raise AdapterError("内核未确认 TUN 切换，请检查 Mihomo 的权限和运行日志。")
            for app in self.since:
                self._reset(app)
            return self._state(snapshot)

    def inspect_connections(self):
        snapshot = self.adapter.snapshot()
        bindings = snapshot["bindings"]
        fallback = {binding.get("group"): app for app, binding in bindings.items()
                    if binding.get("system") and binding.get("valid")}
        items = []
        for connection in _active_connections(snapshot):
            metadata = connection["metadata"]
            chain = connection.get("chains")
            chain = [hop for hop in chain if isinstance(hop, str)] if isinstance(chain, list) else []
            app = _owner(metadata, bindings)
            if app is None and _rule_type(connection.get("rule")) == "match":
                matches = {fallback[hop] for hop in chain if hop in fallback}
                if len(matches) == 1:
                    app = matches.pop()
            fields = {key: connection.get(key) for key in ("start", "rule", "rulePayload")}
            fields.update({key: metadata.get(key) for key in (
                "host", "destinationIP", "network", "protocol", "process", "processPath")})
            item = {key: value if isinstance(value, str) else "" for key, value in fields.items()}
            port = metadata.get("destinationPort")
            item.update(id=connection["id"], app=app, chains=chain,
                        port=str(port) if type(port) in (int, str) else "")
            for key in ("upload", "download"):
                value = connection.get(key)
                item[key] = value if type(value) is int and value >= 0 else None
            binding = bindings.get(app, {})
            if binding.get("valid"):
                rule_limit = binding.get("lastRule") or binding.get("firstRule")
                preempted = _preempting_rule(snapshot, binding.get("group"), rule_limit, item, binding.get("firstRule"))
                if preempted:
                    item["preemptedBy"] = preempted
            items.append((_start(connection), item))
        items.sort(key=lambda pair: pair[0], reverse=True)
        return {"items": [item for _, item in items], "source": self.traffic_source,
                "sampleTime": round(time.time() * 1000), "totals": snapshot.get("trafficTotals", {}),
                "apps": [{"id": app, "label": binding.get("label", app)}
                         for app, binding in bindings.items()]}

    def inspect_rules(self):
        if hasattr(self.adapter, "direct_info"):
            return {"available": False, "items": []}
        rules = self._routing_snapshot().get("rules", [])
        return {"available": True, "items": [
            {"index": index, "type": rule.get("type", ""),
             "payload": rule.get("payload", ""), "proxy": rule.get("proxy", ""),
             "disabled": isinstance(rule.get("extra"), dict) and bool(rule["extra"].get("disabled"))}
            for index, rule in enumerate(rules, 1)
        ]}

    def preview(self, choices):
        with self.lock:
            self.pending = None
            rows = self.state()["apps"]
            if not isinstance(choices, dict) or not choices or set(choices) - {r["app"] for r in rows}:
                raise ValueError("请选择有效的应用和节点")
            changes = []
            for row in rows:
                app = row["app"]
                if app not in choices:
                    continue
                if (not row["valid"] or choices[app] not in row["options"]
                        or row["selected"] not in row["options"]):
                    raise ValueError(row["label"] + "：独立策略组或所选节点不可用")
                if choices[app] != row["selected"]:
                    changes.append({"app": app, "label": row["label"], "group": row["group"],
                                    "from": row["selected"], "to": choices[app],
                                    "activeConnections": row["traffic"]["activeCount"]})
            if not changes:
                raise ValueError("所选策略已经生效，无需切换")
            token = secrets.token_urlsafe(24)
            self.pending = (token, changes, time.monotonic() + PREVIEW_SECONDS)
            return dict(token=token, changes=changes, expiresIn=PREVIEW_SECONDS)

    def _check_proxy(self, change, expected):
        if hasattr(self.adapter, "get_proxy"):
            proxy = self.adapter.get_proxy(change["group"])
            if (not isinstance(proxy, dict) or proxy.get("now") != expected
                    or change["to"] not in (proxy.get("all") or [])):
                raise ValueError("策略组已变化，请刷新并重新预览")
            return
        self._check(change, expected)

    def _check(self, change, expected):
        snapshot = self._routing_snapshot()
        binding = snapshot["bindings"].get(change["app"], {})
        proxy = snapshot["proxies"].get(change["group"], {})
        if (not binding.get("valid") or binding.get("group") != change["group"]
                or proxy.get("now") != expected or change["to"] not in proxy.get("all", [])):
            raise ValueError("策略组已变化，请刷新并重新预览")

    def _run(self, changes):
        # Preflight all rows together so known drift in a later row prevents any write.
        snapshot = self._routing_snapshot()
        for change in changes:
            binding = snapshot["bindings"].get(change["app"], {})
            proxy = snapshot["proxies"].get(change["group"], {})
            options = proxy.get("all") or []
            if (not binding.get("valid") or binding.get("group") != change["group"]
                    or proxy.get("now") != change["from"] or change["from"] not in options
                    or change["to"] not in options):
                raise ValueError("策略组或当前选择已变化，本次未写入任何策略。")
        self._mutation_epoch += 1
        attempted = []
        batch_cm = self.adapter.batch_routing(snapshot) if hasattr(self.adapter, "batch_routing") else nullcontext()
        try:
            with batch_cm:
                for change in changes:
                    self._check_proxy(change, change["from"])
                    attempted.append(change)
                    self.adapter.select(change["app"], change["to"])
                    self._check_proxy(change, change["to"])
            # Verify all targets together before committing local undo state.
            result = self.adapter.snapshot()
            for change in changes:
                binding = result["bindings"][change["app"]]
                if (not binding["valid"] or binding["group"] != change["group"] or
                        result["proxies"][change["group"]]["now"] != change["to"]):
                    raise ValueError("切换结果已发生变化")
        except Exception as error:
            uncertain = []
            for change in reversed(attempted):
                app = change["app"]
                self._reset(app)
                try:
                    observed = self._routing_snapshot()
                    binding = observed["bindings"].get(app, {})
                    proxy = observed["proxies"].get(change["group"], {})
                    if not binding.get("valid") or binding.get("group") != change["group"]:
                        raise ValueError("绑定变化")
                    current = proxy.get("now")
                    if current == change["from"]:
                        continue
                    if current != change["to"] or change["from"] not in (proxy.get("all") or []):
                        raise ValueError("策略组已变化")
                    rollback_cm = (self.adapter.batch_routing(observed)
                                   if hasattr(self.adapter, "batch_routing") else nullcontext())
                    with rollback_cm:
                        self.adapter.select(app, change["from"])
                    self._check_proxy({**change, "to": change["from"]}, change["from"])
                except Exception:
                    uncertain.append(change.get("label", app))
            self._mutation_epoch += 1
            if uncertain:
                self.previous = None
                raise ValueError("切换失败，以下应用的恢复状态未确认：" + "、".join(uncertain)) from error
            raise ValueError("切换失败，未提交；已核对本次尝试的策略组。") from error
        for change in changes:
            self._reset(change["app"])
        self._mutation_epoch += 1
        return result

    def apply(self, token, close_old=False):
        with self.lock:
            if not self.pending or token != self.pending[0]:
                raise ValueError("预览已失效，请重新预览")
            _, changes, deadline = self.pending
            self.pending = None
            if time.monotonic() >= deadline:
                raise ValueError("预览已过期，请重新预览。")
            stale_ids = []
            if close_old:
                try:
                    pre_snap = self.adapter.snapshot()
                    groups = pre_snap["bindings"]
                    changed_apps = {c["app"] for c in changes}
                    for conn in pre_snap.get("connections", []):
                        cid = conn.get("id")
                        metadata = conn.get("metadata")
                        if not isinstance(cid, str) or not cid or not isinstance(metadata, dict):
                            continue
                        owner = _owner(metadata, groups)
                        if owner in changed_apps and not groups.get(owner, {}).get("system"):
                            stale_ids.append(cid)
                        elif _rule_type(conn.get("rule")) == "match":
                            chain = conn.get("chains")
                            if isinstance(chain, list):
                                for app in changed_apps:
                                    b = groups.get(app, {})
                                    if b.get("system") and b.get("group") in chain:
                                        stale_ids.append(cid)
                                        break
                except Exception:
                    stale_ids = []
            try:
                snapshot = self._run(changes)
            except Exception as error:
                self._record("apply", "failed", changes, str(error) if isinstance(error, ValueError) else "切换未确认。")
                raise
            self.previous = changes
            detail = ""
            if close_old and stale_ids:
                closed, failed, _ = self._close_ids(stale_ids[:64])
                detail = f"同时请求断开 {closed} 条旧连接" + (f"（{failed} 条未确认）" if failed else "")
                if closed:
                    snapshot = self.adapter.snapshot()
            self._record("apply", "ok", changes, detail)
            return self._state(snapshot)

    def undo(self, expected=None):
        with self.lock:
            if not self.previous:
                raise ValueError("暂无可撤回的切换")
            inverse = self._inverse()
            if expected is not None and expected != inverse:
                raise ValueError("上次切换已变化，请重新确认要撤回的变更。")
            self.pending = None
            try:
                snapshot = self._run(inverse)
            except Exception as error:
                self._record("undo", "failed", inverse, str(error) if isinstance(error, ValueError) else "撤回未确认。")
                raise
            self.previous = None
            self._record("undo", "ok", inverse)
            return self._state(snapshot)

    def close_old_connections(self, app, ids):
        with self.lock:
            if not isinstance(app, str) or not isinstance(ids, list) or not 1 <= len(ids) <= 64:
                raise ValueError("请选择有效的旧连接列表")
            wanted = {cid for cid in ids if isinstance(cid, str) and cid}
            if not wanted:
                raise ValueError("请选择有效的旧连接列表")
            snapshot = self.adapter.snapshot()
            binding = snapshot["bindings"].get(app)
            if not binding or not binding.get("valid"):
                raise ValueError("该条目专用策略组未确认，无法清理旧连接")
            since = self.since.get(app, time.time())
            groups = snapshot["bindings"]
            targets = []
            for conn in snapshot.get("connections", []):
                cid = conn.get("id")
                if not isinstance(cid, str) or cid not in wanted:
                    continue
                metadata = conn.get("metadata")
                if not isinstance(metadata, dict):
                    continue
                stamp = _start(conn)
                if not stamp or stamp > since:
                    continue
                owner = _owner(metadata, groups)
                if binding.get("system"):
                    chain = conn.get("chains") or []
                    is_match = _rule_type(conn.get("rule")) == "match" and binding.get("group") in chain
                    if not is_match:
                        continue
                elif owner != app:
                    continue
                targets.append(cid)
            if not targets:
                raise ValueError("当前没有可关闭的匹配旧连接，请刷新后重试")
            closed, failed, _ = self._close_ids(targets)
            self._mutation_epoch += 1
            group = binding.get("group", "")
            self._record("close", "ok" if closed and not failed else "failed",
                         [{"app": app, "label": binding.get("label", app), "group": group,
                           "from": f"{len(targets)} 条旧连接", "to": f"已断开 {closed} 条"}],
                         "" if not failed else f"有 {failed} 条连接关闭未确认。")
            return {"closed": closed, "failed": failed, "state": self._state(self.adapter.snapshot())}

    def test_delay(self, name):
        proxies = self._proxies_snapshot()
        if (not isinstance(name, str) or name not in proxies or name == "GLOBAL"
                or name.upper() in ("DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE")):
            raise ValueError("找不到可测速的代理资源")
        delay = self.adapter.test_delay(name)
        with self.lock:
            self._mutation_epoch += 1
        return {"name": name, "delay": delay, "state": self.state()}

    def test_nodes_delay(self, names):
        if (not isinstance(names, list) or not 1 <= len(names) <= 24
                or any(not isinstance(name, str) or not 1 <= len(name) <= 250 for name in names)):
            raise ValueError("请选择有效的节点测速列表。")
        proxies = self._proxies_snapshot()
        wanted = list(dict.fromkeys(names))
        def measure(name):
            proxy = proxies.get(name)
            if not proxy or name.upper() in ("GLOBAL", "DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE") or "all" in proxy:
                return name, None
            try:
                return name, self.adapter.test_delay(name)
            except (AdapterError, ValueError, OSError):
                return name, None
        with ThreadPoolExecutor(max_workers=min(len(wanted), 6)) as pool:
            delays = dict(pool.map(measure, wanted))
        with self.lock:
            self._mutation_epoch += 1
        return {"delays": delays, "state": self.state(), "sampleTime": round(time.time() * 1000)}

    def close_active_connections(self, entries):
        if (not isinstance(entries, list) or not 1 <= len(entries) <= 24
                or any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
                       or not 1 <= len(item["id"]) <= 128 or not isinstance(item.get("start"), str)
                       or len(item["start"]) > 80 for item in entries)):
            raise ValueError("请选择有效的活动连接。")
        wanted = {(item["id"], item["start"]) for item in entries}
        with self.lock:
            active = _active_connections(self.adapter.snapshot())
            ids = [item["id"] for item in active if
                   (item["id"], item.get("start") if isinstance(item.get("start"), str) else "") in wanted]
            closed, failed, _ = self._close_ids(ids)
            if closed:
                self._mutation_epoch += 1
            return {"closed": closed, "failed": failed, "gone": len(wanted) - closed - failed}

    def test_group_delay(self, group_name):
        proxies = self._proxies_snapshot()
        group = proxies.get(group_name)
        if (not isinstance(group_name, str) or group_name == "GLOBAL"
                or not isinstance(group, dict) or not isinstance(group.get("all"), list)):
            raise ValueError("找不到可测速的策略组")
        delays = self.adapter.test_group_delay(group_name)
        with self.lock:
            self._mutation_epoch += 1
        return {"group": group_name, "delays": delays, "count": len(delays),
                "state": self.state()}

    def flush_cache(self, kind):
        with self.lock:
            if kind not in ("fakeip", "dns"):
                raise ValueError("不支持的缓存清理类型")
            self.adapter.flush_cache(kind)
            self._mutation_epoch += 1
            self._record("flush", "ok",
                         [{"app": "kernel", "label": "内核缓存", "group": "",
                           "from": "FakeIP 缓存" if kind == "fakeip" else "DNS 缓存", "to": "已请求清空"}])
            return {"kind": kind, "state": self._state(self.adapter.snapshot())}
