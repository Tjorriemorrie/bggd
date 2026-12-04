#!/usr/bin/env bash
# Build ngx_http_geoip2_module as a dynamic module for nginx.org's nginx, which
# ships no GeoIP2 module, and enable it. Runs as root: from geoip-setup.sh when
# the module is missing or was built for another nginx version, and by hand
# when upgrading nginx (see scripts/deploy.md).
#
# Usage: build-geoip2-module.sh [NGINX_VERSION]   (default: the installed nginx)
#
# A dynamic module loads only into the exact nginx version it was built for,
# which is why nginx is held (apt-mark hold nginx) on the droplet.
set -euo pipefail

GEOIP2_MODULE_VERSION=3.4
MODULE_DIR=/usr/local/lib/nginx/modules
MODULE_SO=$MODULE_DIR/ngx_http_geoip2_module.so
# geoip-setup.sh reads the "for nginx <version>" stamp in this file's first line.
MODULE_CONF=/etc/nginx/modules-enabled/50-mod-http-geoip2.conf

nginx_version=${1:-$(nginx -v 2>&1 | sed -n 's|^nginx version: nginx/\([0-9.]*\).*|\1|p')}
trap 'echo "❌ GeoIP2 module build failed: nginx=${nginx_version:-?}, module=$GEOIP2_MODULE_VERSION, line=$LINENO"' ERR

if [ -z "$nginx_version" ]; then
    echo "❌ Could not determine the nginx version to build the GeoIP2 module for"
    exit 1
fi
echo "🧩 Building GeoIP2 module: nginx=$nginx_version, module=$GEOIP2_MODULE_VERSION"

build_deps="build-essential libmaxminddb-dev libpcre2-dev zlib1g-dev"
if dpkg -s $build_deps >/dev/null 2>&1; then
    echo "🧩 Build dependencies already installed"
else
    echo "🧩 Installing build dependencies: $build_deps"
    apt-get update -qq
    apt-get install -y --no-install-recommends $build_deps
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
curl -fsSL "https://nginx.org/download/nginx-$nginx_version.tar.gz" | tar xz -C "$work"
curl -fsSL "https://github.com/leev/ngx_http_geoip2_module/archive/refs/tags/$GEOIP2_MODULE_VERSION.tar.gz" \
    | tar xz -C "$work"
echo "🧩 Downloaded nginx and GeoIP2 module sources"

# --with-compat makes the module loadable by any nginx of the same version that
# was itself built with --with-compat, as nginx.org's packages are.
cd "$work/nginx-$nginx_version"
./configure --with-compat \
    --add-dynamic-module="$work/ngx_http_geoip2_module-$GEOIP2_MODULE_VERSION" >/dev/null
make modules >/dev/null
echo "🧩 Compiled GeoIP2 module"

# Write beside the target and rename, so a running nginx never has the .so it
# loaded overwritten in place, and nginx never sees a half-written conf.
install -d -m 755 "$MODULE_DIR"
install -m 644 objs/ngx_http_geoip2_module.so "$MODULE_SO.new"
mv -f "$MODULE_SO.new" "$MODULE_SO"
cat > "$MODULE_CONF.new" <<EOF
# Built by deploy/build-geoip2-module.sh for nginx $nginx_version
load_module $MODULE_SO;
EOF
mv -f "$MODULE_CONF.new" "$MODULE_CONF"

echo "✅ GeoIP2 module installed: nginx=$nginx_version, so=$MODULE_SO, conf=$MODULE_CONF"
