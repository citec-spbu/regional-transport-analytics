#!/bin/sh
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
xmllint --noout --nonet --valid "$HERE/requirements.xml"
echo 'requirements.xml: valid against requirements.dtd'
