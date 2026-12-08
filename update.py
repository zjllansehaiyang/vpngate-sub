# -*- coding: utf-8 -*-
"""
VPN Gate 公开节点 -> 住宅 IP 订阅页生成器
- 数据源: VPN Gate 官方公开 API (筑波大学学术实验, 名单本身公开)
- 按国家分组, 每国取 Top 10 "住宅风格" 节点 (排除筑波大学学术网段, 单列展示)
- 生成 configs/<CC>-NN.ovpn (固定槽位名, 链接稳定) + all.zip + index.html
"""
import base64, csv, io, os, shutil, sys, urllib.request, zipfile
from datetime import datetime, timezone

API_URLS = ["https://www.vpngate.net/api/iphone/", "http://www.vpngate.net/api/iphone/"]
ACADEMIC_PREFIX = "219.100.37."   # 筑波大学 VPN Gate 学术网段: 快但不是住宅
TOPN = 10
OUT = os.path.dirname(os.path.abspath(__file__))

def fetch():
    last = None
    for url in API_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            last = e
    raise SystemExit(f"fetch failed: {last}")

def parse(text):
    lines = [l for l in text.splitlines() if l and not l.startswith("*")]
    lines[0] = lines[0].lstrip("#")
    rows = []
    for r in csv.DictReader(io.StringIO("\n".join(lines))):
        if not r.get("OpenVPN_ConfigData_Base64"):
            continue
        try:
            r["_score"] = int(r["Score"]); r["_ping"] = int(r["Ping"])
            r["_speed"] = int(r["Speed"]); r["_sess"] = int(r["NumVpnSessions"])
            r["_uptime_h"] = int(r["Uptime"]) // 3600000
        except Exception:
            continue
        rows.append(r)
    return rows

def parse_ovpn(text):
    """从 .ovpn 文本提取 mihomo openvpn 出站需要的字段"""
    import re
    def block(tag):
        m = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, re.S)
        return m.group(1).strip() if m else None
    def directive(name, default=None):
        m = re.search(rf"^{name}\s+(.+)$", text, re.M)
        return m.group(1).strip() if m else default
    remote = directive("remote", "").split()
    proto = directive("proto", "udp")
    return {
        "server": remote[0] if remote else "",
        "port": int(remote[1]) if len(remote) > 1 else 1194,
        "proto": proto,
        "cipher": directive("cipher", "AES-128-CBC"),
        "auth": directive("auth", "SHA1"),
        "ca": block("ca"), "cert": block("cert"), "key": block("key"),
    }

def pem_block(pem, indent="      "):
    return "\n".join(indent + line for line in pem.strip().splitlines())

def emit_clash(nodes, path):
    """nodes: [(name, ovpn_text)] -> 写出 mihomo (Clash) 订阅 YAML"""
    lines = [
        "mixed-port: 7890",
        "allow-lan: false",
        "mode: rule",
        "log-level: info",
        "dns:",
        "  enable: true",
        "  nameserver:",
        "    - 223.5.5.5",
        "    - 8.8.8.8",
        "proxies:",
    ]
    names = []
    for name, text in nodes:
        p = parse_ovpn(text)
        if not (p["server"] and p["ca"] and p["cert"] and p["key"]):
            continue
        names.append(name)
        lines += [
            f'  - name: "{name}"',
            "    type: openvpn",
            f'    server: {p["server"]}',
            f'    port: {p["port"]}',
            f'    proto: {p["proto"]}',
            f'    udp: {"true" if p["proto"] == "udp" else "false"}',
            f'    cipher: {p["cipher"]}',
            f'    data-ciphers: [{p["cipher"]}]',
            f'    data-ciphers-fallback: {p["cipher"]}',
            f'    auth: {p["auth"]}',
            "    ca: |",
            pem_block(p["ca"]),
            "    cert: |",
            pem_block(p["cert"]),
            "    key: |",
            pem_block(p["key"]),
        ]
    lines += ["proxy-groups:", '  - name: "住宅节点"', "    type: select", "    proxies:", '      - "自动选择"']
    lines += [f'      - "{n}"' for n in names]
    lines += [
        '  - name: "自动选择"',
        "    type: url-test",
        "    url: http://www.gstatic.com/generate_204",
        "    interval: 300",
        "    proxies:",
    ]
    lines += [f'      - "{n}"' for n in names]
    lines += ["rules:", "  - GEOIP,CN,DIRECT", '  - MATCH,住宅节点', ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return len(names)

def main():
    rows = parse(fetch())
    residential, academic = {}, []
    for r in rows:
        if r["IP"].startswith(ACADEMIC_PREFIX):
            academic.append(r)
        else:
            residential.setdefault(r["CountryShort"], []).append(r)
    for v in residential.values():
        v.sort(key=lambda r: -r["_score"])
    academic.sort(key=lambda r: -r["_score"])

    cfgdir = os.path.join(OUT, "configs")
    if os.path.isdir(cfgdir):
        shutil.rmtree(cfgdir)
    os.makedirs(cfgdir)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    sections = []
    clash_nodes = []
    order = sorted(residential.items(), key=lambda kv: -len(kv[1]))
    for cc, nodes in order:
        picks = nodes[:TOPN]
        if not picks:
            continue
        items = []
        for i, r in enumerate(picks, 1):
            fn = f"{cc}-{i:02d}.ovpn"
            raw = base64.b64decode(r["OpenVPN_ConfigData_Base64"])
            with open(os.path.join(cfgdir, fn), "wb") as f:
                f.write(raw)
            clash_nodes.append((f"{cc}-{i:02d} {r['IP']}", raw.decode("utf-8", errors="replace")))
            items.append(
                f'<li><a href="configs/{fn}">{cc}-{i:02d} · {r["IP"]}</a>'
                f'<span>ping {r["_ping"]}ms · {r["_speed"]//1000000}Mbps · '
                f'{r["_sess"]}人在线 · 已运行{r["_uptime_h"]}h · {r["Operator"]}</span></li>')
        sections.append(
            f'<h2>{r["CountryLong"]} ({cc}) · 共{len(nodes)}个住宅节点, 取前{len(picks)}</h2><ul>'
            + "".join(items) + "</ul>")
    if academic:
        items = []
        for i, r in enumerate(academic[:3], 1):
            fn = f"JP-academic-{i:02d}.ovpn"
            raw = base64.b64decode(r["OpenVPN_ConfigData_Base64"])
            with open(os.path.join(cfgdir, fn), "wb") as f:
                f.write(raw)
            clash_nodes.append((f"JP-edu-{i:02d} {r['IP']}", raw.decode("utf-8", errors="replace")))
            items.append(
                f'<li><a href="configs/{fn}">学术-{i:02d} · {r["IP"]}</a>'
                f'<span>ping {r["_ping"]}ms · {r["_speed"]//1000000}Mbps · {r["_sess"]}人在线</span></li>')
        sections.append('<h2>日本学术网 (筑波大学, 快但不是住宅IP)</h2><ul>' + "".join(items) + "</ul>")

    with zipfile.ZipFile(os.path.join(OUT, "all.zip"), "w", zipfile.ZIP_DEFLATED) as z:
        for fn in sorted(os.listdir(cfgdir)):
            z.write(os.path.join(cfgdir, fn), fn)

    n_clash = emit_clash(clash_nodes, os.path.join(OUT, "clash.yaml"))
    print(f"clash.yaml: {n_clash} openvpn nodes")

    total = sum(len(v) for v in residential.values())
    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>VPN Gate 住宅IP订阅</title>
<style>body{{font-family:-apple-system,system-ui,sans-serif;margin:16px;line-height:1.5;color:#222}}
h1{{font-size:20px}} h2{{font-size:16px;margin-top:24px}} ul{{list-style:none;padding:0}}
li{{margin:10px 0}} li span{{display:block;color:#666;font-size:13px}} a{{color:#0b62d6;font-size:16px}}
.note{{background:#fff7e6;border:1px solid #f0d9a0;padding:10px 12px;border-radius:8px;font-size:14px}}</style>
</head><body>
<h1>VPN Gate 住宅 IP 订阅</h1>
<p>更新于 {now} · 当前住宅风格节点共 {total} 个 · 每 6 小时自动更新</p>
<p class="note">用法: 点节点名下载 .ovpn 配置, 导入 OpenVPN Connect 即可连接 (iOS 需先装 OpenVPN Connect)。
注意: 这些是志愿者家用电脑的出口, 慢、不稳、随时下线; 别用于注册账号或传敏感流量。</p>
<p><a href="all.zip">打包下载全部配置 (zip)</a> · <a href="clash.yaml">Clash 订阅文件 clash.yaml</a> (需 mihomo 内核 ≥ 1.19.25 的客户端, 如新版 Clash Verge Rev; 订阅地址就是本页地址把 index 换成 clash.yaml)</p>
{''.join(sections)}
</body></html>"""
    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print(f"done: {total} residential nodes, {len(academic)} academic, countries={ {k: len(v) for k, v in order} }")

if __name__ == "__main__":
    main()
