import bitget.bitget_api as baseApi

from bitget.exceptions import BitgetAPIException

#DEMO


demo_apiKey = "bg_bd118fdece3d93146dcbe005025b1da8"
demo_secretKey = '01f635b2d6bfb3a92bbada343ac621a63fd13450a3f3a02d479df3e3df5e23f4'
demo_passphrase = "ViolaFilippo1"

if __name__ == '__main__':
    #apiKey = "bg_3ee71e05aeb2dcad9cb2d32f6576b7e5"
    #secretKey = 'e0ad0192019ae717806b8fcd6e424525c9c1ebaf833da52e10b45922a3665c88'
    #passphrase = "FilippoAlicepici1"

    # Demo 2:place order by post directly
    baseApi = baseApi.BitgetApi(demo_apiKey, demo_secretKey, demo_passphrase)

    try:
        params = {}
     #   params["productType"] = "umcbl"
        response = baseApi.get("api/v3/copy/futures/portfolio-overview", params)
        print(response)
    except BitgetAPIException as e:
        print("error:" + e.message)

