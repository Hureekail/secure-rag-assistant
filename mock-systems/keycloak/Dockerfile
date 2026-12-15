# syntax=docker/dockerfile:1
# Stand-in for the existing SSO: Keycloak in development mode with a synthetic realm.
FROM quay.io/keycloak/keycloak:26.8.3
COPY --chmod=0555 with-secrets.sh /opt/keycloak/bin/with-secrets.sh
# No --chmod here: BuildKit would apply it to the created import directory as well.
COPY exhibitions-realm.json /opt/keycloak/data/import/exhibitions-realm.json
ENTRYPOINT ["/opt/keycloak/bin/with-secrets.sh"]
CMD ["start-dev", "--import-realm"]
