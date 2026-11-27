@description('Azure region. SWA Free metadata sits here. Use eastus2 (Free is not in all regions).')
param location string = 'eastus2'

@description('SWA resource name')
param staticWebAppName string = 'swa-pfauto'

@description('App Insights connection string (shared with func-pfauto)')
param appInsightsConnectionString string

@description('Storage account name (exposed to managed API as env var)')
param storageAccountName string

@description('Storage account connection string, resolved from Key Vault at DEPLOY TIME by main.bicep (keyVault.getSecret(...)) — see the note on swaSettings below.')
@secure()
param storageConnectionStringSecret string

@description('func-pfauto master key, resolved from Key Vault at DEPLOY TIME by main.bicep — same rationale as storageConnectionStringSecret.')
@secure()
param funcMasterKeySecret string

@description('Learning Loop (FOLLOWUPS #13/#32): fine-grained GitHub PAT (contents:write + pull_requests:write, NO merge/admin), resolved from Key Vault at DEPLOY TIME — same rationale as the two secrets above (managed functions cannot use a runtime Key Vault reference).')
@secure()
param githubLearningPatSecret string

@description('Learning Loop: optional SWA user-id pin (SWA\'s own opaque `userId` from /.auth/me AFTER signing in — NOT an Entra object id, see the note on _owner_ok in web/api/function_app.py). The decision/run endpoints require the `owner` role always; this additionally pins to one specific user id when set. Empty string = roles-only mode. Not a secret, but not hardcoded either.')
param ownerUserId string = ''

@description('EasyGrid Controls card: blob-scoped SAS URL for c5-state/kill-switch.json ONLY (signed against the container\'s stored access policy `easygrid-controls`, so it is revocable in one step). Resolved from Key Vault (swa-c5-killswitch-sas-url) at DEPLOY TIME, like the secrets above. Seed with scripts/seed-c5-control-sas.sh.')
@secure()
param c5KillSwitchSasUrl string

@description('EasyGrid Controls card: blob-scoped SAS URL for c5-state/realign-request.json ONLY (same policy). Key Vault secret swa-c5-realign-sas-url.')
@secure()
param c5RealignSasUrl string

@description('EasyGrid Controls card allowlist: comma-separated SWA userIds (from /.auth/me AFTER signing in — NOT Entra object ids). Empty = nobody may use the controls (fail closed).')
param easygridAdminIds string = ''

@description('Learning Loop rollout phase (spec §11): 1 = dry-run, 2 = read-only, 3 = full loop (decisions + PR mechanics). The Improvement tab is visible at every phase since 2026-11-27; the phase only gates decisions/manual runs. Raised to 3 on 2026-11-27 (Jorge, FOLLOWUPS #132).')
param learningPhase string = '3'

// SWA Free — managed Functions in /api are included.
// No system-assigned identity: verified against Microsoft Learn (2026-07-11)
// that Azure Static Web Apps *managed functions* support neither Key Vault
// app-setting references NOR managed identity, on ANY plan (Standard
// included) — both are explicitly listed as unavailable; only Bring-Your-Own
// Functions gets them. So an identity here would do nothing for the /api app
// settings below — FOLLOWUPS #2 is fixed at the bicep/deploy-time layer
// instead (see swaSettings).
// API pinned to 2022-03-01: 2024-04-01 rejects Free with or without explicit sku.
resource swa 'Microsoft.Web/staticSites@2022-03-01' = {
  name: staticWebAppName
  location: location
  sku: {
    name: 'Free'
    tier: 'Free'
  }
  properties: {
    // No repo wired here — deployment is push-based from GitHub Actions.
    allowConfigFileUpdates: true
    stagingEnvironmentPolicy: 'Enabled'
    provider: 'GitHub'
  }
}

// App settings — exposed to managed API as env vars.
// STORAGE_CONNECTION_STRING / FUNC_MASTER_KEY are resolved from Key Vault at
// DEPLOY TIME (main.bicep's `keyVault.getSecret(...)` calls, fed in via the
// two @secure() params above) and baked in as plain app settings on EVERY
// infra deploy. This is the fix for FOLLOWUPS #2 ("any infra deploy wipes
// these settings") — because the correct current value now comes from this
// template every time, `az deployment group create` SETS it instead of
// wiping it. It is deliberately NOT a live runtime Key Vault reference
// (`@Microsoft.KeyVault(SecretUri=...)`) — verified that managed-functions
// SWAs cannot resolve those (see the note on `swa` above). To rotate either
// secret: update it in Key Vault (scripts/seed-swa-secrets.sh) and redeploy
// infra to pick up the new value.
resource swaSettings 'Microsoft.Web/staticSites/config@2022-03-01' = {
  parent: swa
  name: 'appsettings'
  properties: {
    APPLICATIONINSIGHTS_CONNECTION_STRING: appInsightsConnectionString
    STORAGE_ACCOUNT_NAME: storageAccountName
    FUNCTION_APP_NAME: 'func-pfauto'
    STORAGE_CONNECTION_STRING: storageConnectionStringSecret
    FUNC_MASTER_KEY: funcMasterKeySecret
    GITHUB_LEARNING_PAT: githubLearningPatSecret
    OWNER_USER_ID: ownerUserId
    C5_KILL_SWITCH_SAS_URL: c5KillSwitchSasUrl
    C5_REALIGN_SAS_URL: c5RealignSasUrl
    EASYGRID_ADMIN_IDS: easygridAdminIds
    LEARNING_PHASE: learningPhase
  }
}

output staticWebAppName string = swa.name
output defaultHostname string = swa.properties.defaultHostname
