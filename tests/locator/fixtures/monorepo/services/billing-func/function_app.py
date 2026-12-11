import azure.functions as func

app = func.FunctionApp()


@app.route(route="invoices", methods=["GET"])
def list_invoices(req: func.HttpRequest) -> func.HttpResponse:
    return func.HttpResponse("[]", status_code=200)
