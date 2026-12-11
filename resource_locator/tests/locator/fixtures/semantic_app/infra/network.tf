resource "azurerm_virtual_network" "main" {
  name                = "shop-vnet"
  address_space       = ["10.0.0.0/16"]
  location            = "westeurope"
  resource_group_name = "shop-rg"
}
