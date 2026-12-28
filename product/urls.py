from django.urls import path, include
from .api_views import (
    CategoryAPIViews, 
    
    SendOTPAPIView, 
    VerifyOTPAPIView, 

    
    CategoryListAPIView, 
    ProductListAPIView, 
    ProductDetailAPIView, 
    RelatedProductsAPIView,
    ProductSearchSuggestAPIView,
    AddToCartAPIView,
    CartListAPIView,
    UpdateCartAPIView,
    RemoveCartAPIView,
    AddToWishlistAPIView,
    WishlistAPIView,
    RemoveWishlistAPIView,
    home_slider_api,
    showcase_media_api,
    site_content_api,
    site_pages_api,
    GuestCartRefreshAPIView,
    MergeGuestCartWishlistAPIView,


    ProductSyncForThirdParty,
)
from rest_framework.routers import DefaultRouter

global_api_router = DefaultRouter()
# global_api_router.register(r"categories", GlobalCategoryViewSet, basename="global-category")
# global_api_router.register(r"products", GlobalProductViewSet, basename="global-product")

app_name = "api"



urlpatterns = [
    path("api/category/", CategoryAPIViews.as_view(), name="category_api"),
    # path("api/product/", CradleProductViews.as_view(), name="product_api"),
    
    # path("api/product-fetch/<int:code>/", LandingPageProductViews.as_view(), name="product_fetch_api"),
    # path("api/landing-page/order/create/", LandingPageOrderAPI.as_view(), name="order-create-api"),
    path('api/ecom/home-slider/', home_slider_api, name='home_slider_api'),
    path('api/ecom/showcase-media/', showcase_media_api, name='showcase_media_api'),    
    path('api/ecom/site-content/', site_content_api, name='site_content_api'),    
    path('api/ecom/pages/', site_pages_api, name='site_pages_api'),
    
    path("api/", include(global_api_router.urls)),
    # path("api/order/create/", GlobalOrderCreateApi.as_view(),name="global-order-create" ),

    path('api/send-otp/', SendOTPAPIView.as_view()),
    path('api/verify-otp/', VerifyOTPAPIView.as_view()),

    # path('products/', UnifiedLandingProductAPIView.as_view()),
    # path('order/', UnifiedLandingOrderAPIView.as_view()),

    # ================= CATEGORY =================
    path('api/ecom/categories/', CategoryListAPIView.as_view(), name='category_list'),

    # ================= PRODUCTS =================
    path('api/ecom/products/', ProductListAPIView.as_view(), name='product_list'),
    path('api/ecom/search-suggest/', ProductSearchSuggestAPIView.as_view(), name='product_search_suggest'),
    path('api/ecom/products/<slug:slug>/related/', RelatedProductsAPIView.as_view(), name='product_related'),
    path('api/ecom/products/<slug:slug>/', ProductDetailAPIView.as_view(), name='product_detail'),

    path("cart/add/", AddToCartAPIView.as_view()),
    path("cart/", CartListAPIView.as_view()),
    path("cart/update/<int:cart_id>/", UpdateCartAPIView.as_view()),
    path("cart/remove/<int:cart_id>/", RemoveCartAPIView.as_view()),
    path("cart/guest-refresh/", GuestCartRefreshAPIView.as_view()),


    path('wishlist/add/', AddToWishlistAPIView.as_view()),
    path('wishlist/', WishlistAPIView.as_view()),
    path('wishlist/remove/<int:wishlist_id>/', RemoveWishlistAPIView.as_view()),
    path("cart-wishlist/merge/", MergeGuestCartWishlistAPIView.as_view()),


    # Third Party Product Add by Sync View---------
    path("product-sync/third-party/", ProductSyncForThirdParty.as_view(), name="product_sync_third_party"),
]