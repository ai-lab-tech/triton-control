#!/usr/bin/env bash
# Sourced only by the disposable qualification fixture.
cat > "$1" <<JSON
{"identities":[
 {"name":"owner","credentials":[{"accessKey":"$AWS_ACCESS_KEY_ID","secretKey":"$AWS_SECRET_ACCESS_KEY"}],"actions":["Admin","Read","Write","List","Tagging"]},
 {"name":"models","credentials":[{"accessKey":"$TEST_KEY","secretKey":"$TEST_PASSWORD"}],"actions":["List","Read:*/test/*"]},
 {"name":"answers","credentials":[{"accessKey":"$HANDOFF_KEY","secretKey":"$HANDOFF_PASSWORD"}],"actions":["Read:*/handoff/*"]}
]}
JSON
