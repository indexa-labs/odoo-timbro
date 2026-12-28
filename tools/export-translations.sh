#!/usr/bin/env bash
# Regenerate each connector add-on's translation template (i18n/<module>.pot) from a fresh Odoo 20 Community install,
# then update its Spanish catalog (i18n/es.po) from the template with msgmerge, as OCA's click-odoo-makepot does.
# Usage: tools/export-translations.sh [--check] [MODULE ...]   (default: all 9 connector add-ons)
# ODOO_COMMUNITY_SOURCE reuses an Odoo 20.0 checkout; otherwise ODOO_COMMUNITY_REF is fetched.
# ODOO_COMMUNITY_REF pins the Odoo 20.0 commit/ref fetched when ODOO_COMMUNITY_SOURCE is unset.
# ODOO_DOMINICANA_SOURCE reuses an indexa-labs/odoo-dominicana 20.0 checkout; otherwise the branch is cloned.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

check=false
if [[ "${1:-}" == "--check" ]]; then
  check=true
  shift
fi
all_modules=(timbro l10n_do_timbro payment_timbro payment_timbro_invoicing l10n_do_timbro_pos pos_timbro l10n_do_timbro_pos_restaurant l10n_do_timbro_pos_self_order pos_self_order_timbro)
modules=("${@:-${all_modules[@]}}")
compose=(docker compose --project-directory . -f tools/odoo-20/compose-test.yaml -p "odoo-timbro-i18n-$$")
work="$(mktemp -d)"

cleanup() {
  "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
  [[ -z "${cloned_source:-}" ]] || rm -rf "$cloned_source"
  [[ -z "${cloned_dominicana:-}" ]] || rm -rf "$cloned_dominicana"
  rm -rf "$work"
}
trap cleanup EXIT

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

ODOO_COMMUNITY_REF="${ODOO_COMMUNITY_REF:-efef05a93e5b657e7235808dfa56e29c73f26442}"
if [[ -z "${ODOO_COMMUNITY_SOURCE:-}" ]]; then
  cloned_source="$(mktemp -d)"
  git init --quiet "$cloned_source"
  git -C "$cloned_source" remote add origin https://github.com/odoo/odoo.git
  git -C "$cloned_source" fetch --quiet --depth=1 origin "$ODOO_COMMUNITY_REF"
  git -C "$cloned_source" checkout --quiet FETCH_HEAD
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

cat >"$work/odoo.conf" <<CONF
[options]
db_host = db
db_user = odoo
addons_path = /odoo-src/addons,/odoo-src/odoo/addons,/mnt/odoo-dominicana,/mnt/extra-addons
data_dir = /tmp/odoo-i18n
CONF
chmod 777 "$work"  # the container's odoo user writes the exports here
chmod 644 "$work/odoo.conf"
run=("${compose[@]}" run --rm --no-deps -v "$ODOO_DOMINICANA_SOURCE:/mnt/odoo-dominicana:ro" -v "$work:/work" odoo)
gettext_tool() {
  local program="$1"
  shift
  "${compose[@]}" run --rm --no-deps -v "$work:/work" --entrypoint "$program" odoo "$@"
}

"${compose[@]}" build odoo
"${compose[@]}" up --detach --wait db
# Demo records' names are terms of their add-on too, as in OCA's export from its test database.
"${run[@]}" --config=/work/odoo.conf --database=i18n --init="$(IFS=,; echo "${modules[*]}")" \
  --stop-after-init --with-demo
for module in "${modules[@]}"; do
  template="$module/i18n/$module.pot"
  catalog="$module/i18n/es.po"
  mkdir -p "$module/i18n" "$work/before/$module"
  # --check compares the export with these files as they were, committed or not.
  cp "$template" "$catalog" "$work/before/$module/" 2>/dev/null || true
  "${run[@]}" i18n export --config=/work/odoo.conf --database=i18n --languages pot \
    --output "/work/$module.pot" "$module"
  # Export dates would otherwise change the template and, through msgmerge, the catalog on every run.
  sed '/^"POT-Creation-Date: /d; /^"PO-Revision-Date: /d' "$work/$module.pot" >"$template"
  if [[ -f "$catalog" ]]; then
    # Odoo loads a fuzzy msgstr as a real translation, so msgmerge must not guess one.
    gettext_tool msgmerge --quiet --no-fuzzy-matching --output-file="/work/$module.po" \
      "/mnt/extra-addons/$catalog" "/mnt/extra-addons/$template"
    gettext_tool msgattrib --no-obsolete --output-file="/work/$module.po" "/work/$module.po"
  else
    gettext_tool msginit --no-translator --locale=es --input="/mnt/extra-addons/$template" \
      --output-file="/work/$module.po"
  fi
  cp "$work/$module.po" "$catalog"
  echo "$template $catalog"
done

if [[ "$check" == true ]]; then
  failed=false
  for module in "${modules[@]}"; do
    for file in "$module/i18n/$module.pot" "$module/i18n/es.po"; do
      if ! cmp -s "$work/before/$module/$(basename "$file")" "$file"; then
        echo "$file did not match the add-on's strings; the export updated it:"
        git --no-pager diff --no-index --stat "$work/before/$module/$(basename "$file")" "$file" || true
        failed=true
      fi
    done
  done
  for module in "${modules[@]}"; do
    gettext_tool msgattrib --untranslated --no-obsolete --force-po --output-file="/work/$module.untranslated.po" \
      "/mnt/extra-addons/$module/i18n/es.po"
    # msgattrib keeps the catalog's header, the one msgid "" whose next line is its msgstr.
    untranslated="$(awk '/^msgid / { if ($0 == "msgid \"\"") wrapped = 1; else print "  " $0; next }
      wrapped { if (/^"/) print "  " $0; wrapped = 0 }' "$work/$module.untranslated.po")"
    if [[ -n "$untranslated" ]]; then
      echo "$module/i18n/es.po has msgids without Spanish:"
      echo "$untranslated"
      failed=true
    fi
  done
  if [[ "$failed" == true ]]; then
    echo "Run tools/export-translations.sh, write the Spanish of each new msgid in es.po, and commit both files." >&2
    exit 1
  fi
  echo "Every template and catalog matches the add-ons, and every msgid has its Spanish."
fi
