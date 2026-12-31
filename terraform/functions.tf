resource "azurerm_service_plan" "flex" {
  name                = "asp-${local.id}"
  resource_group_name = azurerm_resource_group.lab.name
  location            = azurerm_resource_group.lab.location
  os_type             = "Linux"
  sku_name            = "FC1" # Flex Consumption: no charge while idle
  tags                = local.tags
}

resource "azurerm_function_app_flex_consumption" "app" {
  name                = "func-${local.id}"
  resource_group_name = azurerm_resource_group.lab.name
  location            = azurerm_resource_group.lab.location
  service_plan_id     = azurerm_service_plan.flex.id
  https_only          = true
  tags                = local.tags

  storage_container_type            = "blobContainer"
  storage_container_endpoint        = "${azurerm_storage_account.host.primary_blob_endpoint}${azurerm_storage_container.package.name}"
  storage_authentication_type       = "UserAssignedIdentity"
  storage_user_assigned_identity_id = azurerm_user_assigned_identity.app.id
  runtime_name                      = "python"
  runtime_version                   = "3.12"
  instance_memory_in_mb             = 2048
  maximum_instance_count            = 40

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  site_config {
    application_insights_connection_string = azurerm_application_insights.lab.connection_string
    minimum_tls_version                    = "1.2"
  }

  app_settings = {
    AZURE_CLIENT_ID = azurerm_user_assigned_identity.app.client_id

    # The provider adds a key-based connection string here, which this account refuses. Empty means
    # that the identity settings below are used.
    AzureWebJobsStorage              = ""
    AzureWebJobsStorage__accountName = azurerm_storage_account.host.name
    AzureWebJobsStorage__credential  = "managedidentity"
    AzureWebJobsStorage__clientId    = azurerm_user_assigned_identity.app.client_id

    SERVICEBUS__fullyQualifiedNamespace = "${azurerm_servicebus_namespace.lab.name}.servicebus.windows.net"
    SERVICEBUS__credential              = "managedidentity"
    SERVICEBUS__clientId                = azurerm_user_assigned_identity.app.client_id

    WORKFLOW_MODE            = var.workflow_mode
    TASK_HUB                 = "claimslab"
    DISPATCH_SCHEDULE        = "0 */${var.schedule_minutes} * * * *"
    WATCHDOG_SCHEDULE        = "30 */5 * * * *"
    STUCK_AFTER_SECONDS      = tostring(var.alert_thresholds.stuck_after_minutes * 60)
    INGESTION_QUEUE          = azurerm_servicebus_queue.ingestion.name
    PROCESSING_QUEUE         = azurerm_servicebus_queue.processing.name
    COSMOS_ENDPOINT          = azurerm_cosmosdb_account.jobs.endpoint
    COSMOS_DATABASE          = azurerm_cosmosdb_sql_database.lab.name
    CLAIMS_ACCOUNT_URL       = trimsuffix(azurerm_storage_account.claims.primary_blob_endpoint, "/")
    CLAIM_REVIEW_LIMIT       = var.review_limit
    FOUNDRY_PROJECT_ENDPOINT = local.project_endpoint
    AGENT_NAME               = var.agent_name
    FAULT_INJECTION          = var.fault_injection ? "enabled" : "disabled"

    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT = "false"
    OTEL_TRACES_SAMPLER                                = "always_on"
  }

  lifecycle {
    # Azure adds this tag itself, to show the app's logs in the portal.
    ignore_changes = [tags["hidden-link: /app-insights-resource-id"]]
  }

  depends_on = [time_sleep.roles]
}
