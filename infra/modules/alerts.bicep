// C5 / EasyGrid trading alerts: an email when the engine's book is not what it decided.
//
// Why (2026-12-01 incident): the SPY buy was rejected for buying power, the account sat in cash for two weeks, and the only
// signals were App Insights ERROR traces and a red label in the portal. These rules email on the same ERROR lines the engine
// already writes, so no code path depends on the alert existing.
//
// The recipient is NOT in this public repo: main.bicep's `alertEmail` comes from the GitHub secret ALERT_EMAIL at deploy
// time, and main.bicep skips this module entirely when it is empty.

param location string
param appInsightsName string
@secure()
param alertEmail string

resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: 'ag-pfauto-trading'
  location: 'global'
  properties: {
    groupShortName: 'pfauto'        // max 12 chars; shown as the SMS/email sender label
    enabled: true
    emailReceivers: [
      {
        name: 'owner'
        emailAddress: alertEmail
        useCommonAlertSchema: true
      }
    ]
  }
}

// C5 HOLDING MISMATCH       : the account does not hold the last acted-on target (logged at most once a day, so one email a day
//                             while it stays wrong; it is also logged once right after a failed verify).
// C5 ORDER SET INCOMPLETE   : a sell did not fill in time / the buy was not sent or was cut (c5/handler.py `_submit`).
// C5 order ... failed       : a submission Alpaca rejected and the lookup did not find.
// Deliberately NOT "C5 reconcile mismatch" (every 15 minutes while the ledger is stale: noise) nor "C5 fail-closed" (FRED
// 5xx blips several times a week; a missed decision still shows up as a holding mismatch).
resource c5TradeAlert 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: 'c5-order-set-incomplete'
  location: location
  properties: {
    displayName: 'C5 / EasyGrid: order set incomplete or holding mismatch'
    description: 'The EasyGrid engine failed to reach its target holding. Check the EasyGrid tab; Re-align at next close fixes a stranded cash book.'
    severity: 1
    enabled: true
    scopes: [ appInsights.id ]
    evaluationFrequency: 'PT15M'
    windowSize: 'PT15M'
    criteria: {
      allOf: [
        {
          query: 'traces | where severityLevel >= 3 | where message startswith "C5 HOLDING MISMATCH" or message startswith "C5 ORDER SET INCOMPLETE" or (message startswith "C5 order " and message has "failed")'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    autoMitigate: false
    muteActionsDuration: 'PT6H'      // one tick can log several lines; one email per incident window
    actions: {
      actionGroups: [ actionGroup.id ]
    }
  }
}
