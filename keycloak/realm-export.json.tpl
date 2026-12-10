{
  "realm": "__KEYCLOAK_REALM__",
  "enabled": true,
  "displayName": "Campus GPU Lab",
  "registrationAllowed": false,
  "resetPasswordAllowed": false,
  "rememberMe": true,
  "loginWithEmailAllowed": true,
  "duplicateEmailsAllowed": false,
  "sslRequired": "none",
  "accessTokenLifespan": 900,
  "ssoSessionIdleTimeout": 3600,
  "ssoSessionMaxLifespan": 28800,
  "roles": {
    "realm": [
      {
        "name": "admin",
        "description": "Campus GPU Lab Administrator"
      },
      {
        "name": "student",
        "description": "Campus GPU Lab Student"
      }
    ]
  },
  "groups": [
    {
      "name": "campus-admins",
      "realmRoles": ["admin"]
    },
    {
      "name": "campus-students",
      "realmRoles": ["student"]
    }
  ],
  "clients": [
    {
      "clientId": "__KEYCLOAK_SPA_CLIENT_ID__",
      "name": "Campus GPU Lab Web UI",
      "enabled": true,
      "publicClient": true,
      "protocol": "openid-connect",
      "standardFlowEnabled": true,
      "implicitFlowEnabled": false,
      "directAccessGrantsEnabled": false,
      "serviceAccountsEnabled": false,
      "redirectUris": [
        "__PUBLIC_BASE_URL__/*"
      ],
      "webOrigins": [
        "__PUBLIC_BASE_URL__",
        "+"
      ],
      "attributes": {
        "pkce.code.challenge.method": "S256",
        "post.logout.redirect.uris": "__PUBLIC_BASE_URL__/*"
      },
      "defaultClientScopes": [
        "web-origins",
        "acr",
        "profile",
        "roles",
        "email"
      ],
      "protocolMappers": [
        {
          "name": "campus-realm-roles",
          "protocol": "openid-connect",
          "protocolMapper": "oidc-usermodel-realm-role-mapper",
          "consentRequired": false,
          "config": {
            "multivalued": "true",
            "userinfo.token.claim": "true",
            "id.token.claim": "true",
            "access.token.claim": "true",
            "claim.name": "roles",
            "jsonType.label": "String"
          }
        },
        {
          "name": "campus-audience",
          "protocol": "openid-connect",
          "protocolMapper": "oidc-audience-mapper",
          "consentRequired": false,
          "config": {
            "included.client.audience": "__KEYCLOAK_SPA_CLIENT_ID__",
            "id.token.claim": "false",
            "access.token.claim": "true"
          }
        }
      ]
    },
    {
      "clientId": "__KEYCLOAK_JUPYTERHUB_CLIENT_ID__",
      "name": "Campus GPU Lab JupyterHub",
      "enabled": true,
      "publicClient": false,
      "clientAuthenticatorType": "client-secret",
      "secret": "__KEYCLOAK_JUPYTERHUB_CLIENT_SECRET__",
      "protocol": "openid-connect",
      "standardFlowEnabled": true,
      "implicitFlowEnabled": false,
      "directAccessGrantsEnabled": false,
      "serviceAccountsEnabled": false,
      "redirectUris": [
        "__PUBLIC_BASE_URL__/hub/oauth_callback"
      ],
      "webOrigins": [
        "__PUBLIC_BASE_URL__"
      ],
      "attributes": {
        "post.logout.redirect.uris": "__PUBLIC_BASE_URL__/*"
      },
      "defaultClientScopes": [
        "web-origins",
        "acr",
        "profile",
        "roles",
        "email"
      ],
      "protocolMappers": [
        {
          "name": "jh-realm-roles",
          "protocol": "openid-connect",
          "protocolMapper": "oidc-usermodel-realm-role-mapper",
          "consentRequired": false,
          "config": {
            "multivalued": "true",
            "userinfo.token.claim": "true",
            "id.token.claim": "true",
            "access.token.claim": "true",
            "claim.name": "roles",
            "jsonType.label": "String"
          }
        }
      ]
    },
    {
      "clientId": "__KEYCLOAK_BACKEND_CLIENT_ID__",
      "name": "Campus GPU Lab Backend Service",
      "enabled": true,
      "publicClient": false,
      "clientAuthenticatorType": "client-secret",
      "secret": "__KEYCLOAK_BACKEND_CLIENT_SECRET__",
      "protocol": "openid-connect",
      "standardFlowEnabled": false,
      "implicitFlowEnabled": false,
      "directAccessGrantsEnabled": false,
      "serviceAccountsEnabled": true,
      "defaultClientScopes": [
        "web-origins",
        "profile",
        "roles",
        "email"
      ]
    }
  ],
  "users": [
    {
      "username": "service-account-__KEYCLOAK_BACKEND_CLIENT_ID__",
      "enabled": true,
      "serviceAccountClientId": "__KEYCLOAK_BACKEND_CLIENT_ID__",
      "clientRoles": {
        "realm-management": [
          "manage-users",
          "view-users",
          "query-users",
          "query-groups",
          "view-realm"
        ]
      }
    }
  ]
}
