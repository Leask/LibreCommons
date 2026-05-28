#!/bin/bash
sudo docker compose -f no_tei_compose.yaml stop
sudo docker compose -f no_tei_compose.yaml up -d --build --force-recreate --remove-orphans
