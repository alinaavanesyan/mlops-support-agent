#!/bin/sh
set -eu
psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set ON_ERROR_STOP=1 \
  --set domain_password="$NIMBUS_DB_PASSWORD" --set agent_password="$AGENT_DB_PASSWORD" <<'SQL'
CREATE ROLE nimbus_domain LOGIN PASSWORD :'domain_password';
CREATE ROLE nimbus_agent LOGIN PASSWORD :'agent_password';
CREATE DATABASE nimbus_domain OWNER nimbus_domain;
CREATE DATABASE nimbus_agent OWNER nimbus_agent;
REVOKE CONNECT ON DATABASE nimbus_domain FROM PUBLIC;
REVOKE CONNECT ON DATABASE nimbus_agent FROM PUBLIC;
GRANT CONNECT ON DATABASE nimbus_domain TO nimbus_domain;
GRANT CONNECT ON DATABASE nimbus_agent TO nimbus_agent;
\connect nimbus_domain
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA nimbusdesk AUTHORIZATION nimbus_domain;
\connect nimbus_agent
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE EXTENSION vector;
CREATE SCHEMA agent AUTHORIZATION nimbus_agent;
CREATE SCHEMA retrieval AUTHORIZATION nimbus_agent;
SQL
