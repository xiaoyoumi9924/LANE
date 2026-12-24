"""Application-level selection and per-connection evidence. No network or file IO."""
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import re
import secrets
from threading import RLock
import time

from adapter import AdapterError, RealAdapter


APPS = ("Codex", "Antigravity")
PREVIEW_SECONDS = 90
LINKED_CLOSE_LIMIT = 64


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


def _domain_exception(rules, binding, metadata, evidence):
    """Only a matching child rule, host, exact process and sole action prove an exception."""
    host = metadata.get("host")
    if (not rules or not isinstance(host, str) or not host
            or metadata.get("processPath") not in binding.get("paths", [])):
        return None
    host = host.lower().rstrip(".")
    for rule in rules:
        kind, value = rule["type"], rule["payload"].lower()
        if (kind == "DOMAIN" and host == value
                or kind == "DOMAIN-SUFFIX" and (host == value or host.endswith("." + value))
                or kind == "DOMAIN-KEYWORD" and value in host):
            if (evidence["chains"] == [rule["policy"]]
                    and _rule_type(evidence["rule"]) == _rule_type(kind)
                    and evidence["rulePayload"].lower() == value):
                return rule
            break
    return None


def _process_role(spec, evidence):
    if spec.get("system"):
        return "默认规则"
    if spec.get("cli"):
        return "命令行"
    path = evidence.get("processPath")
    paths = spec.get("paths") or []
    if path and path in spec.get("extraPaths", []):
        return "附加路径"
    if path and paths and path == paths[0] and not spec.get("legacy"):
        return "主进程"
    if path and path in paths[1:] and not spec.get("legacy"):
        return "Helper"
    return "进程"


def _provider_evidence(connection, known, chain, evidence):
    candidates = known.get("provider-sources") or []
    expected = known.get("provider-name")
    if expected and not candidates:
        candidates = [expected]
    if not candidates:
        return
    # providerChains, when present, is aligned with chains, leaf first.
    providers = connection.get("providerChains")
    provider = (providers[0] if isinstance(providers, list) and providers
                and len(providers) == len(chain) and isinstance(providers[0], str) else "")
    if provider and provider in candidates:
        evidence["provider"] = provider
    elif provider or not expected:
        evidence["providerUncertain"] = True
        reason = ("来源链与订阅不符。" if provider else "多个订阅含同名节点，无法确认实际来源。"
                  if len(candidates) > 1 else "订阅来源读取失败，等待确认。")
        evidence["note"] = reason + evidence["note"]
    elif len(candidates) == 1:
        evidence["provider"] = candidates[0]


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


def _node_source(snapshot, name):
    proxy = snapshot["proxies"].get(name, {})
    sources = proxy.get("provider-sources") or []
    if sources:
        return "、".join(sorted(sources)) + ("（同名待确认）" if len(sources) > 1 else "（来源待确认）")
    if proxy.get("provider-name"):
        return proxy["provider-name"]
    if name in ("DIRECT", "REJECT"):
        return "内置策略"
    if isinstance(proxy.get("all"), list):
        return "策略组"
    transport = (snapshot.get("kernel") or {}).get("transport")
    return {"mock": "模拟", "direct": "本机转发"}.get(transport, "来源待确认")


def _choice_context(snapshot, choices, *, after=False):
    # Include unchanged rows in the confirmation, but never volatile counters or delays.
    proxies = snapshot["proxies"]
    result = {}
    for app, target in choices.items():
        binding = snapshot["bindings"].get(app, {})
        group = proxies.get(binding.get("group"), {})
        selected = target if after else group.get("now")
        nodes = []
        for name in (selected, target):
            proxy = proxies.get(name, {})
            nodes.append((name, name in (group.get("all") or []), proxy.get("type"),
                          proxy.get("provider-name"), tuple(proxy.get("provider-sources") or ()),
                          tuple(proxy.get("all") or ())))
        result[app] = (deepcopy(binding), nodes, snapshot.get("processMode"))
    return result


def _connection_inventory(snapshot, apps):
    """Index only unambiguous, timestamped identities. Never infer age from observation time."""
    bindings = snapshot["bindings"]
    inventory = {app: {} for app in apps}
    seen, ambiguous = set(), set()
    cutoff = time.time()
    for conn in snapshot.get("connections", []):
        cid = conn.get("id") if isinstance(conn, dict) else None
        if not isinstance(cid, str) or not cid:
            continue
        if cid in seen:
            ambiguous.add(cid)
            continue
        seen.add(cid)
        metadata = conn.get("metadata")
        if not isinstance(metadata, dict) or not 0 < _start(conn) <= cutoff:
            continue
        owner = _owner(metadata, bindings)
        if owner is None and _rule_type(conn.get("rule")) == "match":
            chain = conn.get("chains")
            matches = [app for app, b in bindings.items() if b.get("system") and b.get("valid")
                       and isinstance(chain, list) and b.get("group") in chain]
            if len(matches) == 1:
                owner = matches[0]
        if owner not in inventory or not bindings[owner].get("valid"):
            continue
        identity = dict(id=cid, start=conn["start"],
                        destination=metadata.get("host") or metadata.get("destinationIP") or "",
                        **{key: metadata.get(key) or "" for key in
                           ("network", "process", "processPath", "inboundName")})
        if all(isinstance(item, str) for item in identity.values()):
            inventory[owner][cid] = identity
    if ambiguous:
        for items in inventory.values():
            for cid in ambiguous:
                items.pop(cid, None)
    return inventory


@dataclass
class _OldConnections:
    source: str
    operation: str
    target: str
    context: tuple
    items: dict


@dataclass
class _Preview:
    token: str
    source: str
    deadline: float
    choices: dict
    context: dict
    changes: list
    close_old: bool
    close_scope: dict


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
        self.process_samples = {}
        self._frame_time = 0
        self._last_routing = None
        self.pending = None
        self._old_connections = {}
        self._updating_sources = False
        self.previous = None
        self.history = deque(maxlen=8)
        if hasattr(adapter, "set_observer"):
            adapter.set_observer(self.observe_connections)

    def _record(self, action, outcome, changes, detail=""):
        self.history.appendleft(dict(action=action, outcome=outcome, changes=changes,
                                     when=datetime.now(timezone.utc).isoformat(), detail=detail))

    def _reset(self, app):
        self._old_connections.pop(app, None)
        self.since[app] = time.time()
        self.recent.pop(app, None)
        self.samples.pop(app, None)
        self.process_samples.pop(app, None)

    def drop_app(self, app):
        with self.lock:
            self._old_connections.pop(app, None)
            self.pending = None
            self.since.pop(app, None)
            self.seen.pop(app, None)
            self.recent.pop(app, None)
            self.samples.pop(app, None)
            self.process_samples.pop(app, None)
            self._last_routing = None

    def invalidate_routing(self):
        with self.lock:
            self._old_connections.clear()
            self.pending = None
            self._last_routing = None
            self._mutation_epoch += 1

    def lose_source(self):
        """Retire observations and confirmations when the controller may have restarted."""
        with self.lock:
            self.invalidate_routing()
            self.traffic_source = secrets.token_hex(8)
            self.previous = None
            self._frame_time = 0
            if isinstance(self.adapter, RealAdapter):
                self.adapter.clear_display()
            for app in self.since:
                self._reset(app)

    @contextmanager
    def updating_sources(self):
        with self.lock:
            if self._updating_sources:
                raise ValueError("订阅正在刷新，请稍后重试。")
            self._updating_sources = True
            self.invalidate_routing()
        try:
            yield
        finally:
            with self.lock:
                self._updating_sources = False
                self.invalidate_routing()
                if isinstance(self.adapter, RealAdapter):
                    self.adapter.clear_display()
                for app in self.since:
                    self._reset(app)

    def _ingest_connections(self, snapshot):
        groups = snapshot["bindings"]
        proxies = snapshot["proxies"]
        candidates = {app: [] for app in groups}
        traffic_map = {app: {"activeCount": 0, "uploadBytes": 0, "downloadBytes": 0, "hosts": {}} for app in groups}
        unattributed_map = {}
        owners = {}
        rule_positions = {}
        for index, rule in enumerate(snapshot.get("rules", []), 1):
            if not isinstance(rule, dict) or (isinstance(rule.get("extra"), dict) and rule["extra"].get("disabled")):
                continue
            key = (_rule_type(rule.get("type")), str(rule.get("payload") or ""), str(rule.get("proxy") or ""))
            rule_positions[key] = None if key in rule_positions else index
        system_groups = {binding.get("group"): app for app, binding in groups.items()
                         if binding.get("system") and binding.get("valid")}
        for connection in snapshot.get("connections", []):
            if not isinstance(connection, dict) or not isinstance(connection.get("id"), str) or not connection["id"]:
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
            identity = tuple(metadata.get(key) for key in ("processPath", "process", "inboundName"))
            if all(isinstance(v, str) or v is None for v in identity):
                if identity not in owners:
                    owners[identity] = _owner(metadata, groups)
                app = owners[identity]
            else:
                app = None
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
            exceptions = getattr(self.adapter, "domain_exceptions", {}).get(app, ())
            signature = (group, selected, valid, process_mode, tuple(binding.get("paths", [])),
                         tuple(binding.get("names", [])), tuple(binding.get("inNames", [])),
                         tuple(binding.get("recognizedPaths", [])), tuple(binding.get("exceptionPaths", [])), exceptions,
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
                    continue
                leaf = chain[0] if chain else None
                known = proxies.get(leaf)
                node = leaf if ((known is not None and "all" not in known)
                                or leaf in ("DIRECT", "REJECT")) else None
                evidence = {key: connection[key] if isinstance(connection.get(key), str) else "" for key in
                            ("id", "start", "rule", "rulePayload")}
                evidence.update(chains=chain, group=group, **{
                    key: metadata[key] if isinstance(metadata.get(key), str) else ""
                    for key in ("processPath", "process", "network", "inboundName")
                })
                if dest:
                    evidence["destination"] = dest
                evidence["note"] = _udp_reason(snapshot, group, selected, evidence, node)
                spec = getattr(self.adapter, "app_specs", {}).get(app, {})
                evidence["processRole"] = _process_role(spec, evidence)
                key = (_rule_type(evidence.get("rule")), str(evidence.get("rulePayload") or ""))
                positions = [rule_positions[(*key, hop)] for hop in set(chain) if (*key, hop) in rule_positions]
                if len(positions) == 1 and positions[0]:
                    evidence["ruleIndex"] = positions[0]
                status = "未验证"
                if node:
                    # Mihomo orders chains from the concrete proxy outward.
                    # For a nested strategy, look for its hop below our selector.
                    target = proxies.get(selected, {})
                    matched = selected == node
                    if "all" in target:
                        matched = group in chain and selected in chain[:chain.index(group)]
                    exception = _domain_exception(exceptions, binding, metadata, evidence)
                    if exception:
                        # The same domain may also have an unrelated top-level rule.
                        evidence.pop("ruleIndex", None)
                        if metadata.get("processPath") in binding.get("exceptionPaths", []):
                            status = "一致"
                            evidence["note"] = f"命中此应用的域名例外（{exception['payload']} → {node}）"
                        else:
                            evidence["note"] = "动作符合域名例外，但未回读到此进程的前置子规则，需核对。"
                    elif evidence.get("rule") == "Bypass" and node == "DIRECT" and group in chain:
                        status = "一致"
                        if not evidence["note"]:
                            evidence["note"] = f"命中不代理列表（{evidence.get('rulePayload', '')}），已按配置直连"
                    else:
                        status = "一致" if group in chain and matched else "不一致"
                    _provider_evidence(connection, known or {}, chain, evidence)
                    if status == "一致" and evidence.get("providerUncertain"):
                        status = "未验证"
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
                for key in ("provider", "providerUncertain", "processRole", "ruleIndex"):
                    if key in evidence:
                        sample_entry[key] = evidence[key]
                per_process = self.process_samples.setdefault(app, {})
                process_key = str(sample_entry["processPath"] or sample_entry["process"] or evidence["inboundName"])
                if stamp >= per_process.get(process_key, {}).get("stamp", 0):
                    per_process[process_key] = sample_entry
                    if len(per_process) > 64:
                        del per_process[min(per_process, key=lambda k: per_process[k]["stamp"])]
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
        return unattributed, traffic_map

    def observe_frame(self, frame, still_valid=None):
        with self.lock:
            if still_valid and not still_valid():
                return
            if frame["sampleTime"] <= self._frame_time:
                return
            self.adapter.remember_frame(frame)
            self._frame_time = frame["sampleTime"]
            self.observe_connections(frame["connections"])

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

    def _reconcile_old(self, snapshot):
        # Only a full read can retire identities. A stream frame may be partial.
        if not self._old_connections:
            return
        current = _connection_inventory(snapshot, self._old_connections)
        for app, batch in list(self._old_connections.items()):
            context = _choice_context(snapshot, {app: batch.target})[app]
            if batch.source != self.traffic_source or batch.context != context:
                del self._old_connections[app]
                continue
            batch.items = {cid: item for cid, item in batch.items.items()
                           if current[app].get(cid) == item}
            if not batch.items:
                del self._old_connections[app]

    def _state(self, snapshot):
        groups = snapshot["bindings"]
        proxies = snapshot["proxies"]
        for store in (self.since, self.seen, self.recent, self.samples, self.process_samples):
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
        if snapshot.get("sampleTime"):
            self._frame_time = max(self._frame_time, snapshot["sampleTime"])
        unattributed, traffic_map = self._ingest_connections(snapshot)
        self._reconcile_old(snapshot)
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
            processes = sorted(self.process_samples.get(app, {}).values(), key=lambda s: -s["stamp"])
            process_list = [{k: v for k, v in s.items() if k != "stamp"} for s in processes]
            checks = {(s["id"], s["start"]): s for s in [*sample_list, *process_list]}.values()
            consistent_n = sum(1 for s in checks if s["status"] == "一致")
            inconsistent_n = sum(1 for s in checks if s["status"] == "不一致")
            uncertain_n = len(checks) - consistent_n - inconsistent_n
            batch = self._old_connections.get(app)
            stale_list = sorted(batch.items.values(), key=lambda s: s["start"], reverse=True) if batch else []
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
                sampleCount=len(checks),
                uncertainSamples=uncertain_n,
                inconsistentSamples=inconsistent_n,
                mixedSamples=bool(consistent_n and inconsistent_n),
                tunEnable=None if binding.get("system") or not isinstance(kernel, dict) else kernel.get("tunEnable"),
            )
            rows.append(dict(app=app, label=binding.get("label", app), system=bool(binding.get("system")),
                             group=group, selected=selected if valid else None,
                             options=options, node=node, status=status, evidence=evidence,
                             evidenceReason=evidence_reason, check=check,
                             samples=sample_list, processSamples=process_list,
                             observedSince=round(self.since[app] * 1000),
                             traffic=traffic,
                             staleCount=len(stale_list),
                             staleSource=batch.source if batch else None,
                             staleOperation=batch.operation if batch else None,
                             staleConnections=[dict(item) for item in stale_list[:20]],
                             valid=valid, reason=binding.get("reason", "")))
        resources = [_resource(name, proxy) for name, proxy in proxies.items() if name != "GLOBAL"]
        direct = self.adapter.direct_info() if hasattr(self.adapter, "direct_info") else None
        return dict(apps=rows, resources=resources, canUndo=self.previous is not None,
                    undoChanges=self._inverse(), history=list(self.history), mock=self.mock,
                    kernel=kernel, unattributed=unattributed, direct=direct,
                    trafficSource=self.traffic_source,
                    sampleTime=snapshot.get("sampleTime") or round(time.time() * 1000),
                    activeConnectionCount=len(_active_connections(snapshot)))

    def _inverse(self):
        return [{**change, "from": change["to"], "to": change["from"],
                 "fromSource": change["toSource"], "toSource": change["fromSource"]}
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
        snapshot = self._display_snapshot()
        with self.lock:
            if self._mutation_epoch != epoch or seq < self._last_applied_seq:
                self._snapshot_seq += 1
                seq = self._snapshot_seq
                snapshot = self.adapter.snapshot()
            self._last_applied_seq = max(self._last_applied_seq, seq)
            return self._state(snapshot)

    def _display_snapshot(self):
        if isinstance(self.adapter, RealAdapter):
            return self.adapter.snapshot(display=True)
        return self.adapter.snapshot()

    def traffic_summary(self):
        if isinstance(self.adapter, RealAdapter):
            epoch = self._mutation_epoch
            frame = self.adapter.display_connections()
            self.observe_frame(frame, still_valid=lambda: self._mutation_epoch == epoch)
            return dict(active=len(frame["connections"]), source=self.traffic_source,
                        sampleTime=frame["sampleTime"], download=frame.get("downloadTotal"),
                        upload=frame.get("uploadTotal"))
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
            if self._updating_sources:
                raise ValueError("订阅正在刷新，请稍后重新选择。")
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
        snapshot = self._display_snapshot()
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
                "sampleTime": snapshot.get("sampleTime") or round(time.time() * 1000), "totals": snapshot.get("trafficTotals", {}),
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

    def preview(self, choices, close_old=False):
        with self.lock:
            if self._updating_sources:
                raise ValueError("订阅正在刷新，请稍后重新预览。")
            self.pending = None
            snapshot = self.adapter.snapshot()
            rows = self._state(snapshot)["apps"]
            if (not isinstance(choices, dict) or not choices or set(choices) - {r["app"] for r in rows}
                    or not isinstance(close_old, bool)):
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
                    if snapshot["proxies"].get(choices[app], {}).get("provider-sources"):
                        raise ValueError("该节点同名或订阅来源待确认，无法唯一指定出口。")
                    changes.append({"app": app, "label": row["label"], "group": row["group"],
                                    "from": row["selected"], "to": choices[app],
                                    "fromSource": _node_source(snapshot, row["selected"]),
                                    "toSource": _node_source(snapshot, choices[app]),
                                    "activeConnections": row["traffic"]["activeCount"]})
            if not changes:
                raise ValueError("所选策略已经生效，无需切换")
            scope = {}
            if close_old:
                inventory = _connection_inventory(snapshot, (c["app"] for c in changes))
                remaining = LINKED_CLOSE_LIMIT
                for change in changes:
                    app = change["app"]
                    # Freeze the actual IDs now. Never backfill a disappeared connection.
                    scope[app] = dict(list(inventory[app].items())[:remaining])
                    change["closeCount"] = len(scope[app])
                    remaining -= change["closeCount"]
            token = secrets.token_urlsafe(24)
            self.pending = _Preview(token, self.traffic_source, time.monotonic() + PREVIEW_SECONDS,
                                    dict(choices), _choice_context(snapshot, choices), changes, close_old, scope)
            return dict(token=token, changes=deepcopy(changes), expiresIn=PREVIEW_SECONDS,
                        source=self.traffic_source, closeOld=close_old)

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

    def _run(self, changes, plan=None):
        if self._updating_sources:
            raise ValueError("订阅正在刷新，请稍后重新确认。")
        # Preflight all rows together so known drift in a later row prevents any write.
        snapshot = self.adapter.snapshot()
        if plan and (plan.source != self.traffic_source or
                     plan.context != _choice_context(snapshot, plan.choices)):
            raise ValueError("预览中的策略或来源已变化，本次未写入任何策略，请重新预览。")
        for change in changes:
            binding = snapshot["bindings"].get(change["app"], {})
            proxy = snapshot["proxies"].get(change["group"], {})
            options = proxy.get("all") or []
            if (not binding.get("valid") or binding.get("group") != change["group"]
                    or snapshot["proxies"].get(change["to"], {}).get("provider-sources")
                    or proxy.get("now") != change["from"] or change["from"] not in options
                    or change["to"] not in options
                    or _node_source(snapshot, change["from"]) != change["fromSource"]
                    or _node_source(snapshot, change["to"]) != change["toSource"]
                    or change.get("source", self.traffic_source) != self.traffic_source):
                raise ValueError("策略组或当前选择已变化，本次未写入任何策略。")
        before = _connection_inventory(snapshot, (c["app"] for c in changes))
        operation = secrets.token_urlsafe(18)
        started = {}
        choices = plan.choices if plan else {c["app"]: c["to"] for c in changes}
        expected = _choice_context(snapshot, choices, after=True)
        self._mutation_epoch += 1
        attempted = []
        batch_cm = self.adapter.batch_routing(snapshot) if hasattr(self.adapter, "batch_routing") else nullcontext()
        try:
            with batch_cm:
                for change in changes:
                    self._check_proxy(change, change["from"])
                    if not attempted and plan and time.monotonic() >= plan.deadline:
                        raise ValueError("预览已过期，请重新预览。")
                    attempted.append(change)
                    started[change["app"]] = time.time()
                    self.adapter.select(change["app"], change["to"])
                    self._check_proxy(change, change["to"])
            # Verify all targets together before committing local undo state.
            result = self.adapter.snapshot()
            if (_choice_context(result, choices) != expected
                    or (plan and plan.source != self.traffic_source)):
                raise ValueError("切换结果或来源已发生变化")
        except Exception as error:
            if not attempted:
                self._mutation_epoch += 1
                raise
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
        if isinstance(self.adapter, RealAdapter):
            # A cached frame from before the write must not retire the freshly captured set.
            self.adapter.clear_display()
        for change in changes:
            app = change["app"]
            self._reset(app)
            self.seen.pop(app, None)
            self.since[app] = started[app]
            if before[app]:
                self._old_connections[app] = _OldConnections(
                    self.traffic_source, operation, change["to"], expected[app], before[app])
            change["operation"] = operation
            change["source"] = self.traffic_source
        self._mutation_epoch += 1
        return result

    def apply(self, token, close_old=None):
        with self.lock:
            plan = self.pending
            if not plan or token != plan.token:
                raise ValueError("预览已失效，请重新预览")
            self.pending = None
            if time.monotonic() >= plan.deadline:
                raise ValueError("预览已过期，请重新预览。")
            if close_old is not None and close_old is not plan.close_old:
                raise ValueError("断开范围已变化，请重新预览。")
            changes = plan.changes
            try:
                snapshot = self._run(changes, plan)
            except Exception as error:
                self._record("apply", "failed", changes, str(error) if isinstance(error, ValueError) else "切换未确认。")
                raise
            self.previous = changes
            detail = ""
            if plan.close_old:
                self._reconcile_old(snapshot)
                targets = []
                for change in changes:
                    app = change["app"]
                    batch = self._old_connections.get(app)
                    if batch and batch.source == plan.source and batch.operation == change["operation"]:
                        targets.extend(cid for cid, identity in plan.close_scope[app].items()
                                       if batch.items.get(cid) == identity)
                closed, failed, gone = self._close_ids(targets)
                skipped = sum(len(items) for items in plan.close_scope.values()) - len(targets) + gone
                detail = f"同时请求断开 {closed} 条旧连接"
                if skipped or failed:
                    detail += f"（{skipped} 条已消失或身份变化，{failed} 条未确认）"
                if targets:
                    try:
                        snapshot = self.adapter.snapshot()
                    except (AdapterError, OSError, ValueError):
                        detail += "，断开后连接列表未能刷新。"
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

    def close_old_connections(self, app, connections, source, operation):
        with self.lock:
            if (not isinstance(app, str) or not isinstance(connections, list)
                    or not 1 <= len(connections) <= 64):
                raise ValueError("请选择有效的旧连接列表")
            wanted = {}
            for item in connections:
                if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
                        or not isinstance(item.get("start"), str) or not item["start"]
                        or item["id"] in wanted):
                    raise ValueError("请选择有效的旧连接列表")
                wanted[item["id"]] = item["start"]
            batch = self._old_connections.get(app)
            if (not batch or source != self.traffic_source or batch.source != source
                    or operation != batch.operation):
                raise ValueError("旧连接来源或切换记录已变化，请刷新并重新确认。")
            snapshot = self.adapter.snapshot()
            self._reconcile_old(snapshot)
            if self._old_connections.get(app) is not batch:
                raise ValueError("当前没有可关闭的匹配旧连接，请刷新后重试")
            targets = [cid for cid, start in wanted.items() if batch.items.get(cid, {}).get("start") == start]
            if not targets:
                raise ValueError("当前没有可关闭的匹配旧连接，请刷新后重试")
            closed, failed, gone = self._close_ids(targets)
            gone += len(wanted) - len(targets)
            self._mutation_epoch += 1
            binding = snapshot["bindings"][app]
            self._record("close", "ok" if closed and not failed else "failed",
                         [{"app": app, "label": binding.get("label", app), "group": binding["group"],
                           "from": f"{len(targets)} 条旧连接", "to": f"已断开 {closed} 条"}],
                         "" if not failed else f"有 {failed} 条连接关闭未确认。")
            return {"closed": closed, "failed": failed, "gone": gone, "state": self._state(self.adapter.snapshot())}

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
            snapshot = self.adapter.snapshot()
            # A controller DELETE accepts only the ID. Refuse ambiguous or undated identities.
            counts = Counter(c["id"] for c in snapshot.get("connections", [])
                             if isinstance(c, dict) and isinstance(c.get("id"), str))
            active = _active_connections(snapshot)
            ids = [item["id"] for item in active if counts[item["id"]] == 1 and _start(item) > 0
                   and (item["id"], item["start"]) in wanted]
            closed, failed, _ = self._close_ids(ids)
            if isinstance(self.adapter, RealAdapter):
                self.adapter.clear_display()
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
