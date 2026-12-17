#!/bin/sh
# Put the no-agent cron job scripts where Hermes looks for them: <hermes home>/scripts/ (HERMES_HOME, else ~/.hermes).
# Each one written there is a three-line stub that runs the committed script in ops/cron/scripts/ against this
# checkout, so a change merged on GitHub takes effect with the next pull and the stubs never need writing again.
# Prints one line per stub, OK or FAIL.
# Refuses a scripts folder outside /opt/data, the box's write root, symlinks resolved: that is the owner's to set up.
unset CDPATH  # with a CDPATH, the relative cd below could land elsewhere and print that path into $repo
repo=$(cd "$(dirname "$0")/.." && pwd)
home=${HERMES_HOME:-$HOME/.hermes}
root=${HERMES_DATA_ROOT:-/opt/data}
dir="$home/scripts"
canon() {  # the path with symlinks resolved, for a path that may not exist yet (its nearest existing parent is)
  p=$1; rest=
  while [ ! -d "$p" ] && [ "$p" != / ] && [ "$p" != . ]; do rest="/$(basename "$p")$rest"; p=$(dirname "$p"); done
  p=$(cd "$p" && pwd -P) || return 1
  p="${p%/}$rest"
  printf '%s\n' "${p:-/}"
}
inside() {  # $1, symlinks resolved, is the write root or under it
  d=$(canon "$1") && r=$(canon "$root") || return 1
  case "$d/" in "${r%/}"/*) return 0 ;; esac
  return 1
}
case "/$home/" in  # a .. after a folder not made yet is not resolved by canon, and mkdir -p would follow it out
  */../*) echo "FAIL install_cron_scripts: Hermes home $home has a .. in it; not written"; exit 1 ;;
esac
# the scripts folder itself, not only the home: a scripts symlink pointing out of the root is refused too
inside "$dir" || { echo "FAIL install_cron_scripts: $dir is outside $root; not written, the owner decides"; exit 1; }
{ mkdir -p "$dir" && inside "$dir"; } || { echo "FAIL install_cron_scripts: cannot create $dir under $root"; exit 1; }
q=$(printf '%s\n' "$repo" | sed "s/'/'\\\\''/g")  # single-quoted in the stub: a space or a quote in the path is kept
status=0
for name in regime_hourly.sh regime_daily_refresh.sh regime_supervise.sh regime_alerts.sh regime_inbox.sh \
    regime_inbox_ask.sh; do
  tmp="$dir/.$name.$$"
  if printf '%s\n' '#!/bin/sh' "HERMES_REPO=\${HERMES_REPO:-'$q'}; export HERMES_REPO" \
      "exec sh '$q/ops/cron/scripts/$name' \"\$@\"" > "$tmp" && chmod 755 "$tmp" && mv -f "$tmp" "$dir/$name"; then
    echo "OK   install_cron_scripts: $dir/$name runs $repo/ops/cron/scripts/$name"
  else
    rm -f "$tmp"; echo "FAIL install_cron_scripts: could not write $dir/$name"; status=1
  fi
done
exit $status
