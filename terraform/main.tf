data "azurerm_client_config" "current" {}

# Storage, Service Bus, Cosmos DB and Foundry names must be unique across Azure.
resource "random_string" "suffix" {
  length  = 5
  upper   = false
  special = false
}

locals {
  id   = "${var.name}${random_string.suffix.result}"
  tags = { project = "azure-agentic-observability-lab", purpose = "short-lived-lab" }
}

resource "azurerm_resource_group" "lab" {
  name     = "rg-${local.id}"
  location = var.location
  tags     = local.tags
}

# One identity for the function app. It exists before the app, so its roles are ready at first start.
resource "azurerm_user_assigned_identity" "app" {
  name                = "id-${local.id}"
  resource_group_name = azurerm_resource_group.lab.name
  location            = azurerm_resource_group.lab.location
  tags                = local.tags
}
