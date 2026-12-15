// Flex Consumption Function App.
//
// Why Flex over Linux Consumption (Y1):
//   - Linux Consumption is on the retirement path (2028).
//   - Flex uses identity-based storage end-to-end — no shared key, no
//     Azure Files content share, no WEBSITE_CONTENTAZUREFILECONNECTIONSTRING.
//     This eliminates the SSL/cryptography host-start failure mode we hit
//     twice on Y1 (see CLAUDE.md "Deployment lessons").
//   - 40-min timeout ceiling (vs Y1's 10-min cap).
//   - Per-instance memory + scale knobs live in functionAppConfig.
//
// Deployment model: one-deploy from a blob container ('deployment').
// The MI is granted Storage Blob Data Owner at the account scope by
// storage-roles.bicep, which covers reads of the package blob.

param location string
param functionAppName string
param appServicePlanName string
param storageAccountName string
param appInsightsConnectionString string
param keyVaultUri string

@description('Blob container that holds the deployment .zip package.')
param deploymentContainerName string = 'deployment'

resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource appServicePlan 'Microsoft.Web/serverfarms@2024-04-01' = {
  name: appServicePlanName
  location: location
  kind: 'functionapp'
  sku: {
    name: 'FC1'
    tier: 'FlexConsumption'
  }
  properties: {
    reserved: true
  }
}

resource functionApp 'Microsoft.Web/sites@2024-04-01' = {
  name: functionAppName
  location: location
  kind: 'functionapp,linux'
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    serverFarmId: appServicePlan.id
    httpsOnly: true
    functionAppConfig: {
      deployment: {
        storage: {
          type: 'blobContainer'
          value: '${storageAccount.properties.primaryEndpoints.blob}${deploymentContainerName}'
          authentication: {
            type: 'SystemAssignedIdentity'
          }
        }
      }
      scaleAndConcurrency: {
        maximumInstanceCount: 40
        instanceMemoryMB: 2048
      }
      runtime: {
        name: 'python'
        version: '3.11'
      }
    }
    siteConfig: {
      minTlsVersion: '1.2'
      ftpsState: 'Disabled'
      appSettings: [
        // Identity-based AzureWebJobsStorage (no shared key).
        { name: 'AzureWebJobsStorage__accountName',          value: storageAccountName }
        { name: 'AzureWebJobsStorage__credential',           value: 'managedidentity' }
        // Monitoring + app config.
        { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING',     value: appInsightsConnectionString }
        { name: 'KEY_VAULT_URI',                             value: keyVaultUri }
        { name: 'STORAGE_ACCOUNT_NAME',                      value: storageAccountName }
        // Foundry / Claude endpoint.
        { name: 'FOUNDRY_ENDPOINT',                          value: 'https://resource-portfolio-analysis.services.ai.azure.com/anthropic/v1/messages?api-version=2025-04-01-preview' }
        { name: 'FOUNDRY_MODEL',                             value: 'claude-sonnet-4-6' }
        // Runtime knobs — kept in IaC so an infra redeploy does NOT wipe them.
        // (They were previously applied post-deploy; that fragility silently
        // disabled the pipeline after the Flex migration — see CLAUDE.md.)
        //   TZ: crons are ET-local (collector 09:00 ET, auto_executor 09:35 ET).
        //       Without it crons run UTC and auto_executor fires pre-market.
        { name: 'TZ',                                        value: 'America/New_York' }
        //   Paper-only auto-execute at 09:35 ET. NOTE: this overrides the
        //   "Phase 1 clean 30+ days before Phase 2" gate — auto-trading is on.
        { name: 'AUTO_EXECUTE_ENABLED',                      value: 'true' }
        //   Intraday news-momentum Flex engine (flex_intraday, every 15 min,
        //   is_open-gated). Places live (paper) broker orders. Enabled 2026-07-07;
        //   disabled 2026-09-12 for the B1/B2 window; **RE-ENABLED 2026-09-13**
        //   once S1 (the two-trip kill switch) shipped.
        //
        //   WHY OFF: B1 replaced the discovery universe (movers ∩ recent news) and
        //   B2 replaced the exit profile (native OCO bracket, +2%/-1.5%, 2-day time
        //   stop, per-name cap 12%→6%). Neither has traded. The sleeve's own
        //   measured calibration is n=2 / hit_rate 0.0. **S1 (the two-trip kill
        //   switch) shipped 2026-09-13 and is the automatic brake**: new entries
        //   stop on a 0.45 hit-rate floor after 20 graded closed trades, OR on a
        //   2.0% peak-to-trough sleeve drawdown with no trade-count minimum.
        //   A trip is STICKY -- clearing it is a human action.
        //   **S2 (at-close grading / realized expectancy) is still NOT built**
        //   (FOLLOWUPS #108): the 42.9% breakeven remains a quoted floor, not a
        //   measured bar, so watch flex_kill_switch in the snapshot.
        //
        //   This value is the DURABLE one: an `infra/**` deploy replaces the app
        //   setting set wholesale, so a live `az functionapp config appsettings set`
        //   alone would be silently reverted here (see CLAUDE.md deployment
        //   lessons). Change both, or change this.
        //   FLEX_* knobs default in src/flex/config.py; override here only if tuning.
        { name: 'FLEX_ENABLED',                              value: 'true' }
        //   DayTrade Lab (daytrade_manage, every 1 min, clock/window-gated).
        //   Ships OFF — places live (paper) broker orders. Flip to 'true' only
        //   after dry-run validation (POST /api/daytrade {"dry_run":true}) AND
        //   resolving consolidated_source (docs/specs/DayTrade_Lab_v0.1.md §2).
        { name: 'DAYTRADE_ENABLED',                          value: 'false' }
        //   C5 / "EasyGrid" engine (src/c5/, docs/specs/C5_Engine_v1.0.md): trades ONLY its
        //   own paper account, with ONLY these two keys (Key Vault references; the app's
        //   managed identity already holds Key Vault Secrets User on the vault, so no
        //   new role assignment). Core never sees them and C5 never reads Core's.
        //   C5_ENABLED shipped 'false'; Jorge flipped it to 'true' on 2026-10-18 — HERE,
        //   not with `az functionapp config appsettings set` alone (an infra deploy replaces
        //   the app-setting set wholesale and would silently revert a live-only flip).
        { name: 'C5_ALPACA_KEY_ID',                          value: '@Microsoft.KeyVault(SecretUri=${keyVaultUri}secrets/Alpaca-Easygrid-API-Key/)' }
        { name: 'C5_ALPACA_SECRET',                          value: '@Microsoft.KeyVault(SecretUri=${keyVaultUri}secrets/Alpaca-Easygrid-API-Secret/)' }
        { name: 'C5_ENABLED',                                value: 'true' }
        //   Learning Loop reviewer (FOLLOWUPS #13/#32, docs/specs/Learning_Loop_v1.0.md).
        //   Launches on the EXISTING analyzer Foundry deployment — NO new
        //   deployment, no new quota. The Fable 5 upgrade is a config flip
        //   (LEARNING_MODEL + raise the two token budgets below), never code.
        { name: 'LEARNING_MODEL',                            value: 'claude-sonnet-4-6' }
        { name: 'LEARNING_MAX_TOKENS',                       value: '16000' }
        { name: 'LEARNING_BUNDLE_MAX_TOKENS',                value: '150000' }
        //   GitHub token for the reviewer's bundle READS (commits/master + raw config). Anonymous API
        //   calls are 60/h per shared Azure egress IP and 429'd the 2026-12-05 and 12-14 cycles.
        //   Same KV secret as the SWA's GITHUB_LEARNING_PAT, but a LIVE reference here: a rotated
        //   PAT is picked up without an infra deploy. Unset/expired falls back to anonymous (bundle.py).
        { name: 'GITHUB_READ_TOKEN',                         value: '@Microsoft.KeyVault(SecretUri=${keyVaultUri}secrets/github-learning-pat/)' }
        //   Analyzer Claude call on large snapshots can exceed the old 10-min
        //   Consumption cap; Flex allows more. Backstops host.json functionTimeout.
        { name: 'AzureFunctionsJobHost__functionTimeout',    value: '00:40:00' }
        // NOTE — settings intentionally NOT set here (Flex defaults / managed by platform):
        //   FUNCTIONS_EXTENSION_VERSION   (Flex auto-pins ~4)
        //   FUNCTIONS_WORKER_RUNTIME      (moved to functionAppConfig.runtime)
        //   PYTHON_ISOLATE_WORKER_DEPENDENCIES (always-on in Flex)
        //   WEBSITE_CONTENTAZUREFILECONNECTIONSTRING / WEBSITE_CONTENTSHARE (no Azure Files)
        //   WEBSITE_RUN_FROM_PACKAGE       (Flex deployment uses functionAppConfig.deployment)
      ]
    }
  }
}

output principalId string = functionApp.identity.principalId
output functionAppName string = functionApp.name
