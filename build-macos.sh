#!/bin/bash
set -euo pipefail

fail() { printf '错误：%s\n' "$*" >&2; exit 1; }
usage() {
    echo 'MIHOMO_BIN=/path/to/mihomo bash build-macos.sh [--dev | --prepare-release | --release 已签名并装订公证票据的.app] [--offline] [--output-dir 新目录]'
    echo '默认构建本机临时签名开发包。--prepare-release 仅生成待外部签名的输入，--release 仅验证及归档，不签名、不提交公证。'
}

cd "$(dirname "$0")"
mode=""
output=""
offline=0
while (( $# )); do
    case "$1" in
        --dev|--prepare-release|--release)
            [[ -z "$mode" ]] || fail '只能选择一种构建模式。'
            mode="${1#--}"
            if [[ "$mode" == release ]]; then
                shift
                [[ -d "${1:-}" && "$1" == *.app ]] || fail '正式归档需要已经 Developer ID 签名并附带公证票据的 .app。'
                signed_app="$1"
            fi ;;
        --offline) offline=1 ;;
        --output-dir)
            shift
            [[ -n "${1:-}" ]] || fail '请指定输出目录。'
            output="$1" ;;
        --help|-h) usage; exit 0 ;;
        *) usage >&2; fail "未知参数 $1" ;;
    esac
    shift
done
mode="${mode:-dev}"
plist_value() { /usr/libexec/PlistBuddy -c "Print :$2" "$1"; }
info="macOS/Info.plist"
version="$(plist_value "$info" CFBundleShortVersionString)"
build="$(plist_value "$info" CFBundleVersion)"
team="$(plist_value "$info" LANEUpdateTeamID)"
arch="$(uname -m)"
[[ "$arch" == arm64 ]] || fail '当前固定内核仅支持 arm64，请在 Apple Silicon 原生终端中构建。'
if [[ "$mode" != dev ]]; then
    [[ "$team" =~ ^[A-Z0-9]{10}$ ]] || fail '请先在源码 Info.plist 固定经过核实的 Developer ID Team ID。'
    [[ "$offline" == 0 || "$mode" != release ]] || fail '正式归档需要验证公证票据，不能离线。'
fi
output="${output:-$PWD/dist/$mode-$version-$build-$arch}"
[[ ! -L "$output" ]] || fail '输出目录不能是符号链接。'
for name in 代理分配.app LANE-macOS.zip SHA256SUMS.txt; do
    [[ ! -e "$output/$name" && ! -L "$output/$name" ]] || fail "已有 ${name}，请改用新的 --output-dir。"
done

stage="$(mktemp -d "${TMPDIR:-/tmp}/proxy-panel-build.XXXXXX")"
trap 'rm -rf -- "$stage"' EXIT
touch "$stage/.metadata_never_index"
app="$stage/代理分配.app"
resources="$app/Contents/Resources"
mkdir -p "$app/Contents/MacOS" "$resources" "$stage/ProxyPanel.iconset"

# Never execute the supplied kernel. Check the staged copy, not the source path.
source_kernel="${MIHOMO_BIN:-$PWD/bin/mihomo}"
[[ -f "$source_kernel" ]] || fail '缺少固定版本内核，请设置 MIHOMO_BIN 指向已核实的 arm64 文件。'
cp -X "$source_kernel" "$stage/mihomo"
kernel_hash="$(plist_value "$info" LANEMihomoSourceSHA256)"
[[ "$(/usr/bin/shasum -a 256 "$stage/mihomo" | cut -d ' ' -f1)" == "$kernel_hash" ]] || fail 'Mihomo SHA-256 与本地固定版本不符。'
[[ "$(/usr/bin/lipo -archs "$stage/mihomo")" == "$arch" ]] || fail 'Mihomo 架构不符。'

python=""
for candidate in /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Developer/CommandLineTools/usr/bin/python3; do
    if [[ -x "$candidate" ]] && "$candidate" -I -S -B -c 'import sys, ssl, zlib, http.server, ctypes, hashlib, socket, plistlib; sys.exit(sys.version_info < (3, 9))'; then
        python="$candidate"
        break
    fi
done
[[ -n "$python" ]] || fail '需要 Python 3.9+ 及完整标准库，请从 python.org/downloads/macos/ 安装或执行 brew install python。'
"$python" -I -S -B -c '
import json, pathlib, sys
version, kernel, revision = sys.argv[1:]
manifest = json.loads(pathlib.Path("frontend/package.json").read_bytes())
lock = json.loads(pathlib.Path("frontend/package-lock.json").read_bytes())
if not version == manifest["version"] == lock["version"] == lock["packages"][""]["version"]:
    sys.exit("前端、锁文件与原生版本不一致。")
data = pathlib.Path(kernel).read_bytes()
for marker in ("path\tgithub.com/metacubex/mihomo", "build\tGOOS=darwin", "build\tGOARCH=arm64",
               "build\tvcs.revision=" + revision, "build\tvcs.modified=true"):
    if (marker + "\n").encode() not in data:
        sys.exit("Mihomo 来源标记不符。")
' "$version" "$stage/mihomo" "$(plist_value "$info" LANEMihomoRevision)"

if [[ "$mode" == release ]]; then
    /usr/bin/ditto "$signed_app" "$app"
    signed_info="$app/Contents/Info.plist"
    for key in CFBundleIdentifier CFBundleExecutable CFBundleShortVersionString CFBundleVersion LANEUpdateRepository LANEUpdateTeamID LANEMihomoSourceSHA256 LANEMihomoRevision; do
        [[ "$(plist_value "$signed_info" "$key")" == "$(plist_value "$info" "$key")" ]] || fail "正式包 $key 不匹配。"
    done
    [[ "$(plist_value "$signed_info" LANEBuildChannel)" == release ]] || fail '不能发布开发包。'
    publisher="anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = \"$team\""
    /usr/bin/codesign --verify --strict --deep "$app"
    /usr/bin/codesign --verify --strict -R="$publisher and identifier \"local.proxypanel.desktop\" and notarized" "$app"
    /usr/bin/xcrun stapler validate "$app"
    /usr/sbin/spctl --assess --type execute "$app"
    for exe in "$app/Contents/MacOS/ProxyPanel" "$resources/ProxyPanelService" "$resources/mihomo"; do
        [[ -x "$exe" && ! -L "$exe" && "$(/usr/bin/lipo -archs "$exe")" == "$arch" ]] || fail "可执行文件或架构不符 $exe"
        /usr/bin/codesign --verify --strict -R="$publisher" "$exe"
    done
    # Developer ID re-signing changes the bytes. Compare unsigned temporary copies.
    cp -X "$resources/mihomo" "$stage/signed-mihomo"
    /usr/bin/codesign --remove-signature "$stage/mihomo"
    /usr/bin/codesign --remove-signature "$stage/signed-mihomo"
    cmp -s "$stage/mihomo" "$stage/signed-mihomo" || fail '重签后的内核内容与固定版本不一致。'
    mkdir -p "$output"
    /usr/bin/ditto -c -k --sequesterRsrc --keepParent "$app" "$stage/LANE-macOS.zip"
    (cd "$stage" && /usr/bin/shasum -a 256 LANE-macOS.zip > SHA256SUMS.txt)
    mv "$stage/LANE-macOS.zip" "$stage/SHA256SUMS.txt" "$output/"
    printf '%s\n' "$output/LANE-macOS.zip"
    exit 0
fi

if (( offline )); then
    # Do not consult the user's private registry configuration for an offline build.
    export npm_config_offline=true
    export npm_config_userconfig="$stage/user.npmrc" npm_config_globalconfig="$stage/global.npmrc"
    touch "$npm_config_userconfig" "$npm_config_globalconfig"
fi
if [[ ! -d "$PWD/frontend/node_modules" || "$mode" == prepare-release ]]; then
    npm --prefix "$PWD/frontend" ci --no-audit --no-fund
fi
npm --prefix "$PWD/frontend" run build -- --outDir "$stage/frontend" --emptyOutDir
built_html="$stage/frontend/index.html"
grep -q 'nonce="__NONCE__"' "$built_html" || fail '前端构建产物缺少 CSP nonce 占位符。'

cp macOS/Info.plist "$app/Contents/Info.plist"
cp server.py storage.py routing_backup.py core.py adapter.py desktop_apps.py credentials.py direct_proxy.py mihomo_config.py mihomo_runtime.py lane-home-icons.png lane-dark-icons.png "$app/Contents/Resources/"
cp "$built_html" "$app/Contents/Resources/index.html"

sdk="$(xcrun --sdk macosx --show-sdk-path)"
xcrun swiftc -O -sdk "$sdk" -target "$arch-apple-macos13.0" \
    -module-cache-path "$stage/cache" macOS/ProxyPanel.swift macOS/SystemProxy.swift macOS/ServiceManager.swift macOS/AppUpdater.swift -o "$app/Contents/MacOS/ProxyPanel"
xcrun swiftc -O -parse-as-library -sdk "$sdk" -target "$arch-apple-macos13.0" \
    -module-cache-path "$stage/cache" macOS/ProxyPanelService.swift -o "$app/Contents/Resources/ProxyPanelService"
chmod 755 "$app/Contents/Resources/ProxyPanelService"

cp "$stage/mihomo" "$resources/mihomo"
chmod 755 "$resources/mihomo"
xcrun swift -sdk "$sdk" -module-cache-path "$stage/cache" macOS/Icon.swift "$stage/ProxyPanel.iconset"
iconutil -c icns "$stage/ProxyPanel.iconset" -o "$resources/ProxyPanel.icns"
xattr -cr "$app"
if [[ "$mode" == dev ]]; then
    /usr/libexec/PlistBuddy -c 'Set :LANEBuildChannel development' "$app/Contents/Info.plist"
    /usr/bin/codesign --force --sign - "$resources/ProxyPanelService"
    # The pinned binary is already signed. Preserve its exact hash in development.
    /usr/bin/codesign --verify --strict "$resources/mihomo"
    /usr/bin/codesign --force --sign - "$app"
    /usr/bin/codesign --verify --strict --deep "$app"
    echo '本机临时签名开发包，未公证，已停用自动更新。' >&2
else
    /usr/libexec/PlistBuddy -c 'Set :LANEBuildChannel release' "$app/Contents/Info.plist"
    echo '仅供外部 Developer ID 签名、公证及装订票据，尚不可发布。' >&2
fi
mkdir -p "$output"
mv "$app" "$output/"
printf '%s\n' "$output/代理分配.app"
