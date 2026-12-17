#!/usr/bin/env bash
# SPDX-License-Identifier: copyleft-next-0.3.1
# Style and commit-message checks, run from the top of the checkout
# (designs/writing.md, "Checks").
set -o errexit -o nounset -o pipefail

scope=(-- . ':!LICENSES' ':!*.png' ':!*.ico' ':!*.mbx')
status=0
here="$(dirname "${BASH_SOURCE[0]}")"

check_trailers() {
	local where="$1" msg="$2" committer="$3" trailers tag last
	trailers="$(printf '%s\n' "$msg" | git interpret-trailers --parse --no-divider)"
	tag="$(printf '%s\n' "$trailers" | grep --ignore-case --only-matching --max-count=1 \
		--extended-regexp '^(assisted-by|generated-by|co-authored-by):' || true)"
	if [ -n "$tag" ]; then
		echo "error: $where: '$tag' is refused: no trailer marks the use of a tool"
		status=1
	fi
	last="$(printf '%s\n' "$trailers" | grep --ignore-case '^Signed-off-by:' |
		tail --lines=1 | sed 's/^[^:]*:[[:space:]]*//' || true)"
	if [ -z "$last" ]; then
		echo "error: $where: missing Signed-off-by trailer"
		status=1
	elif [ "${last,,}" != "${committer,,}" ]; then
		echo "error: $where: the last Signed-off-by must be the committer's ($committer), not: $last"
		status=1
	fi
}

if [ "${1-}" = "--commit-msg" ]; then
	[ $# -eq 2 ] && [ -r "$2" ] || {
		echo "usage: $0 [--commit-msg FILE]" >&2
		exit 2
	}
	committer="$(git var GIT_COMMITTER_IDENT | sed 's/ [0-9]* [-+][0-9]*$//')"
	msg="$(sed '/^[#;] -* >8 -*$/,$d' "$2" | git stripspace --strip-comments)"
	check_trailers "commit message" "$msg" "$committer"
	printf '%s\n' "$msg" | python3 "$here/check-prose.py" --message - || status=1
	exit "$status"
fi

if git grep --line-number --perl-regexp '[ \t]+$|\r' "${scope[@]}" >/dev/null 2>&1; then
	echo "error: trailing whitespace or a carriage return:"
	git grep --line-number --perl-regexp '[ \t]+$|\r' "${scope[@]}"
	status=1
fi

while IFS= read -r f; do
	[ -s "$f" ] && [ ! -L "$f" ] || continue
	if [ -n "$(tail --bytes=1 "$f")" ]; then
		echo "error: no newline at end of file: $f"
		status=1
	fi
done < <(git ls-files "${scope[@]}")

while IFS= read -r f; do
	[ ! -L "$f" ] || continue
	if ! head --lines=2 "$f" | grep --quiet 'SPDX-License-Identifier: '; then
		echo "error: $f: missing 'SPDX-License-Identifier:' in the first two lines"
		status=1
	fi
done < <(git ls-files "${scope[@]}" | grep --extended-regexp '\.(nix|sh|py|md|rst|yaml|yml|toml|service|path)$' || true)

[ "$status" -eq 0 ] || exit "$status"
echo "style: OK"
