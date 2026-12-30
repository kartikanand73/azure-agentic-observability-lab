resource "azurerm_cognitive_account" "foundry" {
  name                       = "aif-${local.id}"
  resource_group_name        = azurerm_resource_group.lab.name
  location                   = azurerm_resource_group.lab.location
  kind                       = "AIServices"
  sku_name                   = "S0"
  custom_subdomain_name      = "aif-${local.id}"
  project_management_enabled = true
  local_auth_enabled         = false
  tags                       = local.tags
  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_cognitive_account_project" "claims" {
  name                 = "claims"
  cognitive_account_id = azurerm_cognitive_account.foundry.id
  location             = azurerm_resource_group.lab.location
  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_cognitive_deployment" "model" {
  name                 = var.model.name
  cognitive_account_id = azurerm_cognitive_account.foundry.id
  model {
    format  = "OpenAI"
    name    = var.model.name
    version = var.model.version
  }
  sku {
    name     = var.model.sku
    capacity = var.model.capacity
  }
}

# Tells Foundry where to send agent traces. The agent host reads its connection string from this.
resource "azapi_resource" "tracing" {
  type      = "Microsoft.CognitiveServices/accounts/projects/connections@2025-06-01"
  name      = "application-insights"
  parent_id = azurerm_cognitive_account_project.claims.id
  body = {
    properties = {
      category      = "AppInsights"
      target        = azurerm_application_insights.lab.id
      authType      = "ApiKey"
      isSharedToAll = false
      metadata      = { ApiType = "Azure", ResourceId = azurerm_application_insights.lab.id }
    }
  }
  sensitive_body = {
    properties = { credentials = { key = azurerm_application_insights.lab.connection_string } }
  }
  # Azure's published schema doesn't list the AppInsights category yet.
  schema_validation_enabled = false
}

# The agent itself is deployed by scripts/agent.py, because it is code with its own versions.
locals {
  project_endpoint = "https://${azurerm_cognitive_account.foundry.custom_subdomain_name}.services.ai.azure.com/api/projects/${azurerm_cognitive_account_project.claims.name}"
}
