resource "azurerm_storage_account" "assets" {
  name                     = "shopassetsstore"
  resource_group_name      = "shop-rg"
  location                 = "westeurope"
  account_tier             = "Standard"
  account_replication_type = "LRS"
}
