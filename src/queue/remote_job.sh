#!/bin/bash
# applyemall build + check job, run detached on the build host.
#
# Usage: bash JOBDIR/run.sh JOBDIR    (cwd: the kernel checkout)
# JOBDIR/env.sh provides BASE HEAD BUILD_CMD BUILD_EACH WARN_DIFF WARN_FAIL
# CHECKPATCH CHECKPATCH_FAIL_ON.  JOBDIR/pw-check is optional and provides
# verify_signedoff / verify_fixes.
#
# Output: JOBDIR/progress (current step), JOBDIR/*.log,
#         JOBDIR/status.json (written last, atomically).

J="$1"
. "$J/env.sh"
echo $$ > "$J/pid"
: > "$J/results.tsv"
FINISHED=0

progress() { echo "$1" > "$J/progress.tmp" && mv -f "$J/progress.tmp" "$J/progress"; }
result() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >> "$J/results.tsv"; }

finish() {
	[ "$FINISHED" = 1 ] && return
	FINISHED=1
	{
		printf '{"done": true, "base": "%s", "head": "%s", "results": [' "$BASE" "$HEAD"
		sep=""
		while IFS=$'\t' read -r name rc status detail; do
			detail=$(printf '%s' "$detail" | tr -d '"\\')
			printf '%s{"name": "%s", "rc": %d, "status": "%s", "detail": "%s"}' \
				"$sep" "$name" "$rc" "$status" "$detail"
			sep=", "
		done < "$J/results.tsv"
		printf ']}\n'
	} > "$J/status.json.tmp"
	mv -f "$J/status.json.tmp" "$J/status.json"
	progress done
}
trap finish EXIT
trap 'result aborted 1 fail "job interrupted"; exit 1' TERM INT HUP

build() { ( eval "$BUILD_CMD" ) >> "$1" 2>&1; }
count_warn() { grep -cE '(warning|error):' "$1" 2>/dev/null || true; }
co() { git checkout -q -f --detach "$1" >> "$J/checkout.log" 2>&1; }

progress checkout
if ! co "$HEAD"; then
	result checkout 1 fail "cannot check out $HEAD"
	exit 1
fi

# -- build ---------------------------------------------------------------
progress build
: > "$J/build.log"
build_ok=1
if [ "$BUILD_EACH" = 1 ]; then
	commits=$(git rev-list --reverse "$BASE..$HEAD")
else
	commits="$HEAD"
fi
for c in $commits; do
	echo "=== build at $(git log -1 --format='%h %s' "$c")" >> "$J/build.log"
	co "$c"
	if ! build "$J/build.log"; then
		build_ok=0
		result build 1 fail "build failed at $(git log -1 --format=%h "$c")"
		break
	fi
done
co "$HEAD"
[ $build_ok = 1 ] && result build 0 pass "$(echo $commits | wc -w) build(s) ok"

# -- new warnings: rebuild what the series touched at BASE, then at HEAD ----
if [ $build_ok = 1 ] && [ "$WARN_DIFF" = 1 ]; then
	progress warnings
	: > "$J/warn-base.log"; : > "$J/warn-head.log"
	co "$BASE"
	if build "$J/warn-base.log"; then
		co "$HEAD"
		build "$J/warn-head.log"
		old=$(count_warn "$J/warn-base.log")
		new=$(count_warn "$J/warn-head.log")
		if [ "$new" -gt "$old" ]; then
			st=warn; [ "$WARN_FAIL" = 1 ] && st=fail
			result warnings 1 $st "warnings/errors $old -> $new"
		else
			result warnings 0 pass "warnings/errors $old -> $new"
		fi
	else
		co "$HEAD"
		build "$J/warn-head.log"
		result warnings 0 warn "base does not build, warnings not compared"
	fi
	co "$HEAD"
fi

# -- checkpatch, one commit at a time --------------------------------------
progress checkpatch
: > "$J/checkpatch.log"
errs=0; warns=0; cperr=0
for c in $(git rev-list --reverse --no-merges "$BASE..$HEAD"); do
	echo "=== $(git log -1 --format='%h ("%s")' "$c")" >> "$J/checkpatch.log"
	out=$(eval "$CHECKPATCH $c" 2>&1); r=$?
	printf '%s\n\n' "$out" >> "$J/checkpatch.log"
	tot=$(printf '%s\n' "$out" | sed -n 's/^total: \([0-9]*\) errors, \([0-9]*\) warnings, \([0-9]*\) checks.*/\1 \2 \3/p' | tail -1)
	if [ -z "$tot" ]; then
		[ $r != 0 ] && cperr=1
		continue
	fi
	set -- $tot
	errs=$((errs + $1)); warns=$((warns + $2 + $3))
done
if [ $cperr = 1 ] || [ $errs -gt 0 ]; then
	result checkpatch 1 fail "$errs errors, $warns warnings/checks"
elif [ $warns -gt 0 ]; then
	st=warn; [ "$CHECKPATCH_FAIL_ON" = warning ] && st=fail
	result checkpatch 0 $st "$errs errors, $warns warnings/checks"
else
	result checkpatch 0 pass "clean"
fi

# -- verify_signedoff / verify_fixes from pw-check --------------------------
if [ -f "$J/pw-check" ]; then
	sed '/^from=""$/,$d' "$J/pw-check" > "$J/pwcheck-funcs.sh"
	for chk in verify_signedoff verify_fixes; do
		progress $chk
		( . "$J/pwcheck-funcs.sh"; $chk "$BASE..$HEAD" ) > "$J/$chk.log" 2>&1
		r=$?
		if [ $r = 0 ]; then result $chk 0 pass ""; else result $chk $r fail "see $chk.log"; fi
	done
else
	result verify_signedoff 0 skip "pw-check not available"
	result verify_fixes 0 skip "pw-check not available"
fi

co "$HEAD"
exit 0
