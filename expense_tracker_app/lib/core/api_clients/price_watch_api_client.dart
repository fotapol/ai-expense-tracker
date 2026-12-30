part of '../api_client.dart';

class PriceWatchApiClient {
  static Map<String, String> _buildFilterQuery({
    DateTime? fromDate,
    DateTime? toDate,
    List<String>? categoryIds,
    List<String>? subcategoryIds,
    List<String>? labelIds,
    String? targetCurrency,
  }) {
    final query = <String, String>{};
    if (fromDate != null) {
      query['from_occurred_at'] = fromDate.toUtc().toIso8601String();
    }
    if (toDate != null) {
      query['to_occurred_at'] = toDate.toUtc().toIso8601String();
    }
    if (categoryIds != null && categoryIds.isNotEmpty) {
      query['category_ids'] = categoryIds.join(',');
    }
    if (subcategoryIds != null && subcategoryIds.isNotEmpty) {
      query['subcategory_ids'] = subcategoryIds.join(',');
    }
    if (labelIds != null && labelIds.isNotEmpty) {
      query['label_ids'] = labelIds.join(',');
    }
    final cleanedCurrency = targetCurrency?.trim();
    if (cleanedCurrency != null && cleanedCurrency.isNotEmpty) {
      query['target_currency'] = cleanedCurrency.toUpperCase();
    }
    return query;
  }

  static Future<Map<String, dynamic>> getOverview({
    DateTime? fromDate,
    DateTime? toDate,
    List<String>? categoryIds,
    List<String>? subcategoryIds,
    List<String>? labelIds,
    String? targetCurrency,
    String? search,
    int minPurchases = 1,
    bool discountedOnly = false,
    String sortBy = 'purchases_desc',
    int limit = 50,
    int offset = 0,
  }) async {
    final token = await ApiClient._getToken();
    final query = _buildFilterQuery(
      fromDate: fromDate,
      toDate: toDate,
      categoryIds: categoryIds,
      subcategoryIds: subcategoryIds,
      labelIds: labelIds,
      targetCurrency: targetCurrency,
    );
    final cleanedSearch = search?.trim();
    if (cleanedSearch != null && cleanedSearch.isNotEmpty) {
      query['search'] = cleanedSearch;
    }
    query['min_purchases'] = '$minPurchases';
    if (discountedOnly) {
      query['discounted_only'] = 'true';
    }
    query['sort_by'] = sortBy;
    query['limit'] = '$limit';
    query['offset'] = '$offset';

    final uri = Uri.parse(
      '${ApiClient.apiBaseUrl}/v1/price-watch/overview',
    ).replace(queryParameters: query);
    final response = await runWithCoreRequestTimeout(
      http.get(
        uri,
        headers: {
          'Authorization': 'Bearer $token',
          'Content-Type': 'application/json',
        },
      ),
      operationName: 'Load price watch overview',
    );
    await ApiClient._throwIfUnauthorizedResponse(response);
    if (response.statusCode < 200 || response.statusCode >= 300) {
      throw Exception(
        'Price watch overview: ${response.statusCode} ${ApiClient._extractErrorMessage(response)}',
      );
    }
    return jsonDecode(response.body) as Map<String, dynamic>;
  }

  static Future<Map<String, dynamic>> getItemDetail({
    required String itemKey,
    DateTime? fromDate,
    DateTime? toDate,
    List<String>? categoryIds,
    List<String>? subcategoryIds,
    List<String>? labelIds,
    String? targetCurrency,
  }) async {
    final token = await ApiClient._getToken();
    final query = _buildFilterQuery(
      fromDate: fromDate,
      toDate: toDate,
      categoryIds: categoryIds,
      subcategoryIds: subcategoryIds,
      labelIds: labelIds,
      targetCurrency: targetCurrency,
    );
    final encodedKey = Uri.encodeComponent(itemKey);
    final uri = Uri.parse(
      '${ApiClient.apiBaseUrl}/v1/price-watch/items/$encodedKey',
    ).replace(queryParameters: query.isEmpty ? null : query);
    final response = await runWithCoreRequestTimeout(
      http.get(
        uri,
        headers: {
          'Authorization': 'Bearer $token',
          'Content-Type': 'application/json',
        },
      ),
      operationName: 'Load item price history',
    );
    await ApiClient._throwIfUnauthorizedResponse(response);
    if (response.statusCode < 200 || response.statusCode >= 300) {
      throw Exception(
        'Item price history: ${response.statusCode} ${ApiClient._extractErrorMessage(response)}',
      );
    }
    return jsonDecode(response.body) as Map<String, dynamic>;
  }
}
