#!/bin/bash

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"

SOURCEDIR="$SCRIPT_DIR/../doc/source"
BUILDDIR="$SCRIPT_DIR/../doc/build"
SPHINXOPTS="$@"

sphinx-autobuild "$SOURCEDIR" "$BUILDDIR" $SPHINXOPTS