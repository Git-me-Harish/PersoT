#!/usr/bin/env bash
# Run against the disposable CI Compose database.
set -euo pipefail
db=(docker compose -f infra/compose/dev.yml exec -T postgres psql -XAtq -v ON_ERROR_STOP=1 -U orbit -d orbit)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
ids=$("${db[@]}" -F ' ' -c 'SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid()')
read -r decision second task operation <<< "$ids"
digest="repeat('a',64)"
for id in "$decision" "$second"; do
    "${db[@]}" -c "INSERT INTO orbit_approval(decision_id,task_id,operation_id,action_digest,expires_at)
                   VALUES ('$id','$task','$operation',$digest,now()+interval '3 minutes')"
done
settle() { "${db[@]}" -c "SELECT orbit_settle_approval('$1',$digest,$2)"; }
claim() { "${db[@]}" -c "SELECT orbit_claim_approval('$1','$task','$operation',$2)"; }
test "$(claim "$decision" "$digest")" = f
settle "$decision" true > "$tmp/first" &
first=$!
settle "$decision" true > "$tmp/second" &
second_pid=$!
wait "$first"
wait "$second_pid"
test "$(sort "$tmp/first" "$tmp/second")" = $'f\nt'
test "$(settle "$second" true)" = t
test "$(claim "$decision" "repeat('b',64)")" = f
# Fail the intent insert inside a transaction. The approved review must stay usable.
"${db[@]}" <<SQL
BEGIN;
ALTER TABLE orbit_write_intent ADD CHECK (operation_id <> '$operation');
DO \$\$
BEGIN
    BEGIN
        PERFORM orbit_claim_approval('$decision','$task','$operation',$digest);
        RAISE EXCEPTION 'expected intent insert to fail';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    IF (SELECT state FROM orbit_approval WHERE decision_id='$decision') <> 'approved' THEN
        RAISE EXCEPTION 'failed intent consumed approval';
    END IF;
END;
\$\$;
ROLLBACK;
SQL
claim "$decision" "$digest" > "$tmp/first" &
first=$!
claim "$second" "$digest" > "$tmp/second" &
second_pid=$!
wait "$first"
wait "$second_pid"
test "$(sort "$tmp/first" "$tmp/second")" = $'f\nt'
test "$(claim "$decision" "$digest")" = f
test "$(claim "$second" "$digest")" = f
for scenario in rejected expired; do
    id=$("${db[@]}" -c 'SELECT gen_random_uuid()')
    "${db[@]}" -c "INSERT INTO orbit_approval(decision_id,task_id,operation_id,action_digest,expires_at)
                   VALUES ('$id','$task',gen_random_uuid(),$digest,now()+interval '3 minutes')"
    test "$(settle "$id" "$([[ $scenario == expired ]] && echo true || echo false)")" = t
    if [[ $scenario == expired ]]; then
        "${db[@]}" -c "UPDATE orbit_approval SET expires_at=now()-interval '1 second' WHERE decision_id='$id'"
    fi
    test "$("${db[@]}" -c "SELECT orbit_claim_approval(decision_id,task_id,operation_id,action_digest)
                           FROM orbit_approval WHERE decision_id='$id'")" = f
done
