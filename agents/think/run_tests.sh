#!/bin/sh
cd "$(dirname "$0")" && exec python3 -W ignore::ResourceWarning -m unittest discover -s tests -v "$@"
