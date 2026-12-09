#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"
mkdir -p dist
stage="$(mktemp -d "${TMPDIR:-/tmp}/proxy-panel-build.XXXXXX")"
touch "$stage/.metadata_never_index"
app="$stage/代理分配.app"
destination="$PWD/dist/代理分配.app"
trap 'if [[ -d "$stage/previous.app" && ! -e "$destination" ]]; then mv "$stage/previous.app" "$destination"; fi; rm -rf -- "$stage"' EXIT

mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$stage/ProxyPanel.iconset"
cp macOS/Info.plist "$app/Contents/Info.plist"
cp server.py storage.py core.py adapter.py desktop_apps.py credentials.py direct_proxy.py mihomo_config.py mihomo_runtime.py index.html lane-home-icons.png lane-dark-icons.png "$app/Contents/Resources/"

sdk="$(xcrun --sdk macosx --show-sdk-path)"
arch="$(uname -m)"
xcrun swiftc -O -sdk "$sdk" -target "$arch-apple-macos13.0" \
    -module-cache-path "$stage/cache" macOS/ProxyPanel.swift macOS/SystemProxy.swift macOS/ServiceManager.swift macOS/AppUpdater.swift -o "$app/Contents/MacOS/ProxyPanel"
xcrun swiftc -O -parse-as-library -sdk "$sdk" -target "$arch-apple-macos13.0" \
    -module-cache-path "$stage/cache" macOS/ProxyPanelService.swift -o "$app/Contents/Resources/ProxyPanelService"
chmod 755 "$app/Contents/Resources/ProxyPanelService"

mihomo_src=""
for candidate in \
    "${MIHOMO_BIN:-}" \
    "$PWD/bin/mihomo" \
    "/opt/homebrew/bin/mihomo" \
    "/usr/local/bin/mihomo" \
    "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo-alpha" \
    "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo"; do
    if [[ -n "$candidate" && -f "$candidate" && -x "$candidate" ]]; then
        if lipo -archs "$candidate" 2>/dev/null | grep -qw "$arch"; then
            mihomo_src="$candidate"
            break
        fi
    fi
done
if [[ -n "$mihomo_src" ]]; then
    cp "$mihomo_src" "$app/Contents/Resources/mihomo"
    chmod 755 "$app/Contents/Resources/mihomo"
    echo "Bundled Mihomo kernel ($arch): $mihomo_src" >&2
else
    echo "警告：未找到匹配架构 ($arch) 的 Mihomo 二进制；应用仍可构建，但内置内核模式不可用。可通过 MIHOMO_BIN=/path/to/mihomo 指定。" >&2
fi

xcrun swift -sdk "$sdk" -module-cache-path "$stage/cache" macOS/Icon.swift "$stage/ProxyPanel.iconset"
iconutil -c icns "$stage/ProxyPanel.iconset" -o "$app/Contents/Resources/ProxyPanel.icns"
xattr -cr "$app"
codesign --force --sign - "$app/Contents/Resources/ProxyPanelService"
if [[ -f "$app/Contents/Resources/mihomo" ]]; then
    codesign --force --sign - "$app/Contents/Resources/mihomo"
fi
codesign --force --sign - "$app"
codesign --verify --strict --deep "$app"

if [[ -e "$destination" || -L "$destination" ]]; then
    if [[ -L "$destination" || "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$destination/Contents/Info.plist")" != "local.proxypanel.desktop" ]]; then
        echo "已有不同的构建产物，无法替换：$destination" >&2
        exit 1
    fi
    mv "$destination" "$stage/previous.app"
fi
mv "$app" "$destination"
lsreg="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
if [[ -x "$lsreg" ]]; then
    "$lsreg" -f "$destination" >/dev/null 2>&1 || true
fi
if [[ "${1:-}" == "--release" ]]; then
    zip_name="LANE-macOS.zip"
    zip_path="$PWD/dist/$zip_name"
    rm -f "$zip_path" "$PWD/dist/SHA256SUMS.txt"
    /usr/bin/ditto -c -k --sequesterRsrc --keepParent "$destination" "$zip_path"
    (cd "$PWD/dist" && /usr/bin/shasum -a 256 "$zip_name" > "SHA256SUMS.txt")
fi
printf '%s\n' "$destination"
