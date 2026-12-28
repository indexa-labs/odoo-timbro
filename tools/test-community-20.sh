#!/usr/bin/env bash
# Install the Timbro connector add-ons on a fresh Odoo 20 Community database and run their tests.
# ODOO_COMMUNITY_SOURCE reuses an Odoo 20.0 checkout; otherwise ODOO_COMMUNITY_REF is fetched.
# ODOO_COMMUNITY_REF pins the Odoo 20.0 commit/ref fetched when ODOO_COMMUNITY_SOURCE is unset.
# ODOO_DOMINICANA_SOURCE reuses an indexa-labs/odoo-dominicana 20.0 checkout; otherwise the branch is cloned.
# ODOO_TEST_ADDONS (comma-separated) puts only those add-ons of this repository on the addons path.
# ODOO_ENTERPRISE_SOURCE adds an Odoo 20.0 Enterprise checkout to the addons path.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

modules="${ODOO_TEST_MODULES:-timbro,l10n_do_timbro,payment_timbro,payment_timbro_invoicing,l10n_do_timbro_pos,pos_timbro,l10n_do_timbro_pos_restaurant,l10n_do_timbro_pos_self_order,pos_self_order_timbro}"
tags="${ODOO_TEST_TAGS:-/timbro,/l10n_do_timbro,/payment_timbro,/payment_timbro_invoicing,/l10n_do_timbro_pos,/pos_timbro,/l10n_do_timbro_pos_restaurant,/l10n_do_timbro_pos_self_order,/pos_self_order_timbro}"
compose=(docker compose --project-directory . -f tools/odoo-20/compose-test.yaml -p "odoo-timbro-test-$$")

cleanup() {
  "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
  [[ -z "${cloned_source:-}" ]] || rm -rf "$cloned_source"
  [[ -z "${cloned_dominicana:-}" ]] || rm -rf "$cloned_dominicana"
  [[ -z "${staged_addons:-}" ]] || rm -rf "$staged_addons"
}
trap cleanup EXIT

if [[ -n "${ODOO_TEST_ADDONS:-}" ]]; then
  staged_addons="$(mktemp -d)"
  IFS=, read -ra addons <<<"$ODOO_TEST_ADDONS"
  cp -R "${addons[@]}" "$staged_addons/"
  chmod -R a+rX "$staged_addons"
  export ODOO_TEST_ADDONS_DIR="$staged_addons"
  echo "Add-ons on the path: ${addons[*]}"
fi

if [[ -z "${ODOO_DOMINICANA_SOURCE:-}" ]]; then
  if [[ -d ../odoo-dominicana/l10n_do_fiscal ]]; then
    ODOO_DOMINICANA_SOURCE="../odoo-dominicana"
  else
    cloned_dominicana="$(mktemp -d)"
    git clone --quiet --depth=1 --branch=20.0 https://github.com/indexa-labs/odoo-dominicana.git "$cloned_dominicana"
    chmod 755 "$cloned_dominicana"
    ODOO_DOMINICANA_SOURCE="$cloned_dominicana"
  fi
fi
ODOO_DOMINICANA_SOURCE="$(realpath "$ODOO_DOMINICANA_SOURCE")"
echo "odoo-dominicana 20.0 source: $(git -C "$ODOO_DOMINICANA_SOURCE" rev-parse HEAD 2>/dev/null || echo "$ODOO_DOMINICANA_SOURCE")"

addons_path=/odoo-src/addons,/odoo-src/odoo/addons,/mnt/odoo-dominicana
run_options=(--volume "$ODOO_DOMINICANA_SOURCE:/mnt/odoo-dominicana:ro")
if [[ -n "${ODOO_ENTERPRISE_SOURCE:-}" ]]; then
  addons_path+=,/odoo-enterprise
  run_options+=(--volume "$(realpath "$ODOO_ENTERPRISE_SOURCE"):/odoo-enterprise:ro")
  echo "Odoo 20.0 Enterprise source: $(git -C "$ODOO_ENTERPRISE_SOURCE" rev-parse HEAD 2>/dev/null || echo "not a git checkout")"
fi

ODOO_COMMUNITY_REF="${ODOO_COMMUNITY_REF:-efef05a93e5b657e7235808dfa56e29c73f26442}"
if [[ -z "${ODOO_COMMUNITY_SOURCE:-}" ]]; then
  cloned_source="$(mktemp -d)"
  git init --quiet "$cloned_source"
  git -C "$cloned_source" remote add origin https://github.com/odoo/odoo.git
  git -C "$cloned_source" fetch --quiet --depth=1 origin "$ODOO_COMMUNITY_REF"
  git -C "$cloned_source" checkout --quiet FETCH_HEAD
  # The container's odoo user must be able to read the checkout.
  chmod 755 "$cloned_source"
  export ODOO_COMMUNITY_SOURCE="$cloned_source"
fi
ODOO_COMMUNITY_SOURCE="$(realpath "$ODOO_COMMUNITY_SOURCE")"
export ODOO_COMMUNITY_SOURCE
if ! grep -q '"ret_15_income_person"' "$ODOO_COMMUNITY_SOURCE/addons/l10n_do/data/template/account.tax-do.csv" 2>/dev/null; then
  echo "Error: ODOO_COMMUNITY_SOURCE ($ODOO_COMMUNITY_SOURCE) is stale (missing ret_15_income_person in l10n_do)." >&2
  echo "Use an Odoo 20.0 Community checkout at or after commit 89ffcfcac7c3, or unset ODOO_COMMUNITY_SOURCE to fetch $ODOO_COMMUNITY_REF." >&2
  exit 1
fi
echo "Odoo 20.0 source: $(git -C "$ODOO_COMMUNITY_SOURCE" rev-parse HEAD 2>/dev/null || echo "not a git checkout")"

"${compose[@]}" build odoo
"${compose[@]}" up --detach --wait db
"${compose[@]}" run --rm --no-deps "${run_options[@]}" odoo \
  --config=/dev/null \
  --database=test \
  --db_host=db \
  --db_user=odoo \
  --addons-path="$addons_path,/mnt/extra-addons" \
  --data-dir=/tmp/odoo-test \
  --init="$modules" \
  --test-enable \
  --test-tags="$tags" \
  --stop-after-init \
  --log-level=test \
  --max-cron-threads=0
