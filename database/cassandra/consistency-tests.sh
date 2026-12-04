#!/usr/bin/env bash
# Scénarios de réplication et de cohérence Cassandra (cahier des charges, section 5.8).
#
# Lancement (depuis la racine du dépôt, avec un kubectl qui voit le namespace) :
#   bash database/cassandra/consistency-tests.sh | tee docs/cassandra-tests-output.txt
#
# Les nœuds sont rendus indisponibles en réduisant le StatefulSet (2 réplicas arrête
# cassandra-2, 1 réplica arrête aussi cassandra-1). En remontant à 3, chaque nœud
# revient avec son disque (PVC) et ses données. Les tests utilisent un keyspace
# séparé, consistency_test (RF=3) : les données de l'application ne sont pas touchées.
# Durée : environ 8 minutes. Pendant le scénario 4, la collecte (QUORUM) échoue.
set -uo pipefail

NS=urban-mobility
KS=consistency_test
TABLE="$KS.kv"
START=$(date -u +%Y-%m-%dT%H:%M:%S)  # pour ne garder que les logs de ce test

title() { printf '\n==================== %s ====================\n' "$*"; }
note() { printf '# %s\n' "$*"; }

# Requête CQL sur un nœud donné, avec un niveau de cohérence donné.
cql() {
    local pod=$1 level=$2 query=$3
    printf '\n$ [%s] CONSISTENCY %s; %s\n' "$pod" "$level" "$query"
    local out
    out=$(kubectl -n "$NS" exec "$pod" -- cqlsh --request-timeout=60 -e "CONSISTENCY $level; $query" 2>&1)
    local code=$?
    printf '%s\n' "$out" | grep -v '^Consistency level set' | sed '/^$/d; s/^/  /'
    if [ $code -eq 0 ]; then echo "  -> RÉUSSI"; else echo "  -> ÉCHEC"; fi
}

nodes() {
    echo
    echo "\$ nodetool status $KS"
    kubectl -n "$NS" exec cassandra-0 -- nodetool status "$KS" 2>/dev/null \
        | grep -E '^(--|UN|DN|UJ|UL|DL)' | sed 's/^/  /'
}

# Hints gardés par cassandra-0 (le coordinateur) : un fichier par nœud absent,
# nommé d'après son Host ID (voir nodetool status).
hints() {
    echo
    echo "\$ [cassandra-0] ls /opt/cassandra/data/hints"
    kubectl -n "$NS" exec cassandra-0 -- sh -c 'ls -s /opt/cassandra/data/hints | grep hints || echo "(aucun fichier de hints)"' \
        | sed 's/^/  /'
}

# Livraisons de hints faites depuis le début de ce test (logs de cassandra-0).
hint_deliveries() {
    echo
    echo "\$ [cassandra-0] grep 'Finished hinted handoff' system.log"
    kubectl -n "$NS" exec cassandra-0 -- sh -c 'grep "Finished hinted handoff" /var/log/cassandra/system.log' 2>/dev/null \
        | awk -v since="$START" '$3 >= since' | sed 's/.*\] //; s/^/  /'
    note "($(kubectl -n "$NS" exec cassandra-0 -- sh -c 'grep "Finished hinted handoff" /var/log/cassandra/system.log' 2>/dev/null | awk -v since="$START" '$3 >= since' | wc -l) livraison(s) depuis le début du test)"
}

schema_agreement() {  # tous les nœuds ont la même version du schéma
    echo
    echo "\$ nodetool describecluster (versions du schéma)"
    local waited=0
    until [ "$(kubectl -n "$NS" exec cassandra-0 -- nodetool describecluster 2>/dev/null | sed -n '/Schema versions/,/^$/p' | grep -c '\[')" -eq 1 ]; do
        sleep 5; waited=$((waited + 5)); [ $waited -ge 120 ] && break
    done
    kubectl -n "$NS" exec cassandra-0 -- nodetool describecluster 2>/dev/null | sed -n '/Schema versions/,/^$/p' | sed '/^$/d; s/^/  /'
}

count_up() {
    kubectl -n "$NS" exec cassandra-0 -- nodetool status 2>/dev/null | grep -c '^UN'
}

scale() {
    local replicas=$1
    echo
    echo "\$ kubectl -n $NS scale statefulset cassandra --replicas=$replicas"
    kubectl -n "$NS" scale statefulset cassandra --replicas="$replicas" >/dev/null
    if [ "$replicas" -eq 3 ]; then
        kubectl -n "$NS" rollout status statefulset cassandra --timeout=900s >/dev/null
    fi
    # Attendre que Cassandra voie le bon nombre de nœuds « UN » (Up/Normal)
    local waited=0
    until [ "$(count_up)" -eq "$replicas" ]; do
        sleep 5
        waited=$((waited + 5))
        [ $waited -ge 600 ] && { echo "  !! délai dépassé"; break; }
    done
    note "nœuds Up/Normal vus par cassandra-0 : $(count_up)"
}

value() {  # lit la valeur d'une clé sur un nœud, à un niveau donné
    cql "$1" "$2" "SELECT id, value FROM $TABLE WHERE id = '$3';"
}

# Lit N fois la même clé et compte les valeurs obtenues. En ONE, le coordinateur
# interroge un seul réplica, pas toujours le même : une copie en retard peut répondre.
reads() {
    local pod=$1 level=$2 key=$3 n=$4
    printf '\n$ %s lectures : [%s] CONSISTENCY %s; SELECT value FROM %s WHERE id = %s;\n' \
        "$n" "$pod" "$level" "$TABLE" "'$key'"
    for _ in $(seq 1 "$n"); do
        kubectl -n "$NS" exec "$pod" -- cqlsh -e "CONSISTENCY $level; SELECT value FROM $TABLE WHERE id = '$key';" 2>&1 \
            | sed -n '/^-/{n;p}' | sed 's/^ *//'
    done | sort | uniq -c | sed 's/^ *\([0-9]*\) /  \1 fois : /'
}

# Copie locale d'une clé sur le disque d'un nœud (sans passer par un coordinateur) :
# la mémoire est d'abord écrite sur disque (flush), puis les SSTables sont lues.
local_copy() {
    local pod=$1 key=$2
    echo
    echo "\$ [$pod] nodetool flush + sstabledump -d -k $key (copie locale sur disque)"
    kubectl -n "$NS" exec "$pod" -- sh -c "nodetool flush $KS kv; for f in \$(nodetool getsstables $KS kv $key); do /opt/cassandra/tools/bin/sstabledump \$f -d -k $key; done" 2>&1 \
        | grep -o 'value=[^]]*' | sed 's/^/  /'
}

wait_hints_on_disk() {  # les hints sont gardés en mémoire puis écrits sur disque toutes les 10 s
    note "Attente de 15 s : écriture des hints sur disque"
    sleep 15
}

# ---------------------------------------------------------------------------
title "Préparation : keyspace de test en RF=3"
cql cassandra-0 ALL "DROP KEYSPACE IF EXISTS $KS;"
cql cassandra-0 ALL "CREATE KEYSPACE $KS WITH replication = {'class': 'SimpleStrategy', 'replication_factor': 3};"
cql cassandra-0 ALL "CREATE TABLE $TABLE (id text PRIMARY KEY, value text);"
schema_agreement
nodes

# ---------------------------------------------------------------------------
title "Scénario 1 : cluster sain (3 nœuds)"
note "RF=3 : chaque ligne est copiée sur les 3 nœuds :"
echo
echo "\$ nodetool getendpoints $KS kv s1-one"
kubectl -n "$NS" exec cassandra-0 -- nodetool getendpoints "$KS" kv s1-one | sed 's/^/  /'
for level in ONE QUORUM ALL; do
    key="s1-$(echo "$level" | tr 'A-Z' 'a-z')"
    cql cassandra-0 "$level" "INSERT INTO $TABLE (id, value) VALUES ('$key', 'écrit en $level');"
    value cassandra-0 "$level" "$key"
done

# ---------------------------------------------------------------------------
title "Scénario 2 : un nœud indisponible (cassandra-2 arrêté)"
scale 2
nodes
for level in ONE QUORUM ALL; do
    key="s2-$(echo "$level" | tr 'A-Z' 'a-z')"
    cql cassandra-0 "$level" "INSERT INTO $TABLE (id, value) VALUES ('$key', 'écrit en $level sans cassandra-2');"
    value cassandra-0 "$level" "$key"
done
note "Écritures manquées par cassandra-2, gardées par le coordinateur (hints) :"
wait_hints_on_disk
kubectl -n "$NS" exec cassandra-0 -- nodetool status 2>/dev/null | awk '$1=="DN"{print "# Host ID de cassandra-2 (DN) : "$7}' 
hints

# ---------------------------------------------------------------------------
title "Scénario 3 : retour du nœud et convergence"
scale 3
nodes
note "Attente de la livraison des hints à cassandra-2 (3 min max) :"
for _ in $(seq 1 36); do
    kubectl -n "$NS" exec cassandra-0 -- sh -c 'ls /opt/cassandra/data/hints | grep -q hints' || break
    sleep 5
done
hints
hint_deliveries
note "Hints livrés : la copie de cassandra-2 est à jour sans aucune réparation."
note "10 lectures en ONE coordonnées par cassandra-2 : toujours la bonne valeur."
reads cassandra-2 ONE s2-one 10
reads cassandra-2 ONE s2-quorum 10
note "Lecture en ALL : les 3 copies répondent, cassandra-2 compris :"
value cassandra-0 ALL s2-one

# ---------------------------------------------------------------------------
title "Scénario 4 : deux nœuds indisponibles (cassandra-1 et cassandra-2 arrêtés)"
scale 1
nodes
for level in ONE QUORUM ALL; do
    key="s4-$(echo "$level" | tr 'A-Z' 'a-z')"
    cql cassandra-0 "$level" "INSERT INTO $TABLE (id, value) VALUES ('$key', 'écrit en $level avec un seul nœud');"
    value cassandra-0 "$level" "$key"
done
note "Données écrites quand le cluster était sain, relues avec un seul nœud :"
value cassandra-0 ONE s1-all
value cassandra-0 QUORUM s1-all
scale 3
nodes

# ---------------------------------------------------------------------------
title "Scénario 5 : cohérence (écriture en ONE, lecture en ONE puis QUORUM)"
note "Hinted handoff coupé sur les 3 nœuds : la copie manquée ne sera PAS renvoyée"
note "au retour du nœud (on simule une absence plus longue que la fenêtre des hints)."
for pod in cassandra-0 cassandra-1 cassandra-2; do
    echo "\$ [$pod] nodetool disablehandoff"
    kubectl -n "$NS" exec "$pod" -- nodetool disablehandoff
done
cql cassandra-0 ALL "INSERT INTO $TABLE (id, value) VALUES ('s5', 'v1 (ancienne)');"
scale 2
cql cassandra-0 ONE "INSERT INTO $TABLE (id, value) VALUES ('s5', 'v2 (nouvelle)');"
wait_hints_on_disk
hints
scale 3
nodes
note "Copies locales : cassandra-0 a v2, cassandra-2 a toujours v1 (aucun hint)."
local_copy cassandra-0 s5
local_copy cassandra-2 s5
note "20 lectures en ONE : un seul réplica répond, choisi par le coordinateur (le plus"
note "rapide selon le « dynamic snitch ») : si c'est cassandra-2, la réponse est v1."
reads cassandra-2 ONE s5 20
note "10 lectures en QUORUM : 2 copies sur 3 sont comparées ; au moins une a v2,"
note "et la plus récente (horodatage) gagne : toujours v2."
reads cassandra-2 QUORUM s5 10
note "Lecture en ALL : les 3 copies sont comparées, celle de cassandra-2 est en retard,"
note "elle est réparée (read repair) avant la réponse."
value cassandra-2 ALL s5
note "Copie locale de cassandra-2 après la réparation :"
local_copy cassandra-2 s5
note "10 lectures en ONE après la réparation : toujours v2."
reads cassandra-2 ONE s5 10
for pod in cassandra-0 cassandra-1 cassandra-2; do
    echo "\$ [$pod] nodetool enablehandoff"
    kubectl -n "$NS" exec "$pod" -- nodetool enablehandoff
done

title "Fin : état final du cluster"
nodes
