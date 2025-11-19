#!/bin/bash
sudo docker compose stop
sudo docker compose up -d --build --force-recreate
