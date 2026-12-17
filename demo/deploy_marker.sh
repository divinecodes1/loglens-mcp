#!/usr/bin/env sh
# Record a deploy event in Loki (stream {job="deploys"}) so correlate_with_deploys can see it.
#   ./deploy_marker.sh payments payments-v1.5.0 "switch to new PSP client"
SERVICE=$1; VERSION=$2; DESC=${3:-release}
TS=$(date +%s%N)
curl -s -XPOST "${LOKI_URL:-http://localhost:3100}/loki/api/v1/push" -H 'content-type: application/json' --data-binary @- <<JSON
{"streams":[{"stream":{"job":"deploys","service":"$SERVICE"},
  "values":[["$TS","{\"service\":\"$SERVICE\",\"version\":\"$VERSION\",\"description\":\"$DESC\"}"]]}]}
JSON
echo "deploy marker sent: $SERVICE $VERSION"
