import 'dart:async';

import 'package:flutter/material.dart';

import '../core/analytics_filters.dart';
import '../core/api_client.dart';
import '../core/auto_refresh_state_mixin.dart';
import '../core/launch_error_copy.dart';
import '../core/localized_dates.dart';
import '../core/money_formatter.dart';
import '../core/period_filter.dart';
import '../core/price_watch_models.dart';
import '../core/redesign_system.dart';
import '../core/session_invalidation.dart';
import '../core/taxonomy_localization.dart';
import '../l10n/app_localizations.dart';
import '../widgets/analytics_shared.dart';
import '../widgets/filter_bottom_sheet.dart';
import '../widgets/price_sparkline.dart';
import 'price_watch_item_detail_screen.dart';

enum _MoversMode { increases, drops }

class PriceWatchScreen extends StatefulWidget {
  const PriceWatchScreen({super.key});

  @override
  State<PriceWatchScreen> createState() => _PriceWatchScreenState();
}

class _PriceWatchScreenState extends State<PriceWatchScreen>
    with WidgetsBindingObserver, AutoRefreshStateMixin<PriceWatchScreen> {
  static const int _pageSize = 30;

  final TextEditingController _searchController = TextEditingController();
  Timer? _searchDebounce;

  AnalyticsFilters _filters = const AnalyticsFilters(
    period: PeriodFilter.allTime,
  );
  bool _repeatedOnly = false;
  bool _discountedOnly = false;
  PriceWatchSortBy _sortBy = PriceWatchSortBy.purchasesDesc;
  _MoversMode _moversMode = _MoversMode.increases;

  bool _isLoading = true;
  bool _isLoadingMore = false;
  String? _error;
  int _requestId = 0;
  PriceWatchOverview? _overview;
  List<PriceWatchItemSummary> _items = const [];

  @override
  Duration get autoRefreshInterval => const Duration(minutes: 1);

  @override
  Future<void> performAutoRefresh() async {
    if (_isLoading || _isLoadingMore) return;
    await _loadOverview(showLoader: false);
  }

  @override
  void initState() {
    super.initState();
    _loadOverview();
  }

  @override
  void dispose() {
    _searchDebounce?.cancel();
    _searchController.dispose();
    super.dispose();
  }

  bool get _hasActiveQueryOrToggle =>
      _searchController.text.trim().isNotEmpty ||
      _repeatedOnly ||
      _discountedOnly ||
      _filters.hasScopedFilters ||
      _filters.period != PeriodFilter.allTime;

  Future<void> _loadOverview({
    bool showLoader = true,
    bool append = false,
  }) async {
    final request = ++_requestId;
    if (append) {
      if (_isLoadingMore) return;
      setState(() => _isLoadingMore = true);
    } else if (showLoader) {
      setState(() {
        _isLoading = true;
        _error = null;
      });
    }

    try {
      final range = _filters.dateRange;
      final offset = append ? _items.length : 0;
      final payload = await ApiClient.getPriceWatchOverview(
        fromDate: range.start,
        toDate: range.end,
        categoryIds: _filters.categoryIds.isNotEmpty
            ? _filters.categoryIds
            : null,
        subcategoryIds: _filters.subcategoryIds.isNotEmpty
            ? _filters.subcategoryIds
            : null,
        labelIds: _filters.labelIds.isNotEmpty ? _filters.labelIds : null,
        search: _searchController.text.trim(),
        minPurchases: _repeatedOnly ? 2 : 1,
        discountedOnly: _discountedOnly,
        sortBy: _sortBy.apiValue,
        limit: _pageSize,
        offset: offset,
      );
      if (!mounted || request != _requestId) return;

      final parsed = PriceWatchOverview.fromJson(payload);
      setState(() {
        _overview = parsed;
        _items = append ? [..._items, ...parsed.items] : parsed.items;
        if (_moversMode == _MoversMode.increases &&
            parsed.biggestIncreases.isEmpty &&
            parsed.biggestDrops.isNotEmpty) {
          _moversMode = _MoversMode.drops;
        } else if (_moversMode == _MoversMode.drops &&
            parsed.biggestDrops.isEmpty &&
            parsed.biggestIncreases.isNotEmpty) {
          _moversMode = _MoversMode.increases;
        }
        _isLoading = false;
        _isLoadingMore = false;
        _error = null;
      });
    } catch (error) {
      if (await maybeHandleExpiredSession(error)) return;
      if (!mounted || request != _requestId) return;
      setState(() {
        _error = friendlyLaunchErrorMessage(
          error,
          fallback: context.tr('price_watch_load_error'),
        );
        _isLoading = false;
        _isLoadingMore = false;
      });
    }
  }

  void _onSearchChanged(String _) {
    _searchDebounce?.cancel();
    _searchDebounce = Timer(const Duration(milliseconds: 300), () {
      if (!mounted) return;
      _loadOverview(showLoader: false);
    });
    setState(() {});
  }

  Future<void> _openFilters() async {
    final result = await FilterBottomSheet.show(
      context,
      selectedPeriod: _filters.period,
      selectedCustomRange: _filters.customRange,
      selectedCategoryIds: _filters.categoryIds,
      selectedSubcategoryIds: _filters.subcategoryIds,
      selectedLabelIds: _filters.labelIds,
    );
    if (result == null || !mounted) return;

    setState(() {
      _filters = _filters.copyWith(
        period: result['period'] as String? ?? _filters.period,
        customRange: result['custom_range'] as PeriodDateRange?,
        categoryIds: List<String>.from(result['category_ids'] ?? const []),
        subcategoryIds: List<String>.from(
          result['subcategory_ids'] ?? const [],
        ),
        labelIds: List<String>.from(result['label_ids'] ?? const []),
      );
    });
    await _loadOverview();
  }

  Future<void> _openSortSheet() async {
    final selected = await showModalBottomSheet<PriceWatchSortBy>(
      context: context,
      backgroundColor: ShellStyles.surface(context),
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (sheetContext) {
        return SafeArea(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  context.tr('price_watch_sort_title'),
                  style: TextStyle(
                    color: ShellStyles.textPrimary(context),
                    fontSize: 18,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 8),
                for (final option in PriceWatchSortBy.values)
                  ListTile(
                    contentPadding: const EdgeInsets.symmetric(horizontal: 8),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(14),
                    ),
                    title: Text(
                      context.tr(option.labelKey),
                      style: TextStyle(
                        color: ShellStyles.textPrimary(context),
                        fontWeight: option == _sortBy
                            ? FontWeight.w700
                            : FontWeight.w500,
                      ),
                    ),
                    trailing: option == _sortBy
                        ? Icon(
                            AppIcons.check,
                            size: 18,
                            color: ShellStyles.accent(context),
                          )
                        : null,
                    onTap: () => Navigator.pop(sheetContext, option),
                  ),
              ],
            ),
          ),
        );
      },
    );
    if (selected == null || selected == _sortBy || !mounted) return;
    setState(() => _sortBy = selected);
    await _loadOverview(showLoader: false);
  }

  void _openItemDetail(PriceWatchItemSummary item) {
    Navigator.push(
      context,
      MaterialPageRoute(
        builder: (_) => PriceWatchItemDetailScreen(
          itemKey: item.itemKey,
          initialTitle: item.displayName,
          filters: _filters,
        ),
      ),
    );
  }

  String _formatUnitPrice(String currency, double price, String? unit) {
    final formatted = formatMoney(currency, price);
    if (unit == null || unit.isEmpty) return formatted;
    return '$formatted / $unit';
  }

  Widget _buildFilterAction() {
    final hasScoped =
        _filters.hasScopedFilters || _filters.period != PeriodFilter.allTime;
    final accentTone = ShellStyles.accentTone(context);
    return InkWell(
      key: const ValueKey('price-watch-filter-button'),
      borderRadius: BorderRadius.circular(18),
      onTap: _openFilters,
      child: Ink(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        decoration: BoxDecoration(
          color: hasScoped
              ? accentTone.container
              : ShellStyles.elevatedSurface(context),
          borderRadius: BorderRadius.circular(18),
          border: Border.all(
            color: hasScoped ? accentTone.border : ShellStyles.border(context),
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              AppIcons.slidersHorizontal,
              size: 16,
              color: hasScoped
                  ? accentTone.foreground
                  : ShellStyles.textPrimary(context),
            ),
            const SizedBox(width: 8),
            Text(
              context.tr('filters_title'),
              style: TextStyle(
                color: hasScoped
                    ? accentTone.foreground
                    : ShellStyles.textPrimary(context),
                fontSize: 12,
                fontWeight: FontWeight.w700,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSavingsHeroCard(
    BuildContext context,
    PriceWatchOverview overview,
  ) {
    final summary = overview.summary;
    final currency = overview.currency;
    final successColor = ShellStyles.success(context);
    final errorColor = ShellStyles.error(context);
    final avgChange = summary.averagePriceChangePct;
    final avgChangeColor = avgChange == null
        ? ShellStyles.textMuted(context)
        : avgChange > 0
        ? errorColor
        : avgChange < 0
        ? successColor
        : ShellStyles.textPrimary(context);

    return AnalyticsSurfaceCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                width: 40,
                height: 40,
                alignment: Alignment.center,
                decoration: ShellStyles.iconBadgeDecoration(
                  context,
                  color: successColor.withValues(alpha: 0.14),
                  radius: 12,
                ),
                child: Icon(AppIcons.tag, size: 19, color: successColor),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Text(
                  context.tr('price_watch_savings_heading'),
                  style: TextStyle(
                    color: ShellStyles.textSecondary(context),
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 14),
          Wrap(
            spacing: 10,
            runSpacing: 8,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(
                formatMoney(currency, summary.totalSavings),
                key: const ValueKey('price-watch-total-savings'),
                style: TextStyle(
                  color: summary.totalSavings > 0
                      ? successColor
                      : ShellStyles.textPrimary(context),
                  fontSize: 30,
                  fontWeight: FontWeight.w900,
                  letterSpacing: -0.5,
                ),
              ),
              if (summary.effectiveSavingsRatePct != null)
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 5,
                  ),
                  decoration: BoxDecoration(
                    color: successColor.withValues(alpha: 0.14),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(
                      color: successColor.withValues(alpha: 0.35),
                    ),
                  ),
                  child: Text(
                    context.tr(
                      'price_watch_savings_rate',
                      params: {
                        'rate': summary.effectiveSavingsRatePct!
                            .toStringAsFixed(1),
                      },
                    ),
                    style: TextStyle(
                      color: successColor,
                      fontSize: 11,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            summary.discountedItemsCount > 0
                ? context.tr(
                    'price_watch_savings_items_summary',
                    params: {
                      'items': summary.discountedItemsCount.toString(),
                      'receipts': summary.receiptsWithDiscountsCount.toString(),
                    },
                  )
                : context.tr('price_watch_no_savings_yet'),
            style: TextStyle(
              color: ShellStyles.textMuted(context),
              fontSize: 12,
              height: 1.35,
            ),
          ),
          const SizedBox(height: 16),
          LayoutBuilder(
            builder: (context, constraints) {
              final stacked = constraints.maxWidth < 300;
              final kpiTracked = _buildKpiTile(
                context,
                label: context.tr('price_watch_kpi_tracked'),
                value: summary.trackedItemsCount.toString(),
                subtitle: context.tr(
                  'price_watch_kpi_unique_items',
                  params: {'count': summary.totalUniqueItemsCount.toString()},
                ),
              );
              final kpiInflation = _buildKpiTile(
                context,
                label: context.tr('price_watch_kpi_avg_change'),
                value: avgChange != null
                    ? formatSignedPercentage(avgChange)
                    : '—',
                valueColor: avgChangeColor,
                subtitle: context.tr(
                  'price_watch_kpi_movers_split',
                  params: {
                    'up': summary.priceIncreasedItemsCount.toString(),
                    'down': summary.priceDecreasedItemsCount.toString(),
                  },
                ),
              );
              if (stacked) {
                return Column(
                  children: [
                    kpiTracked,
                    const SizedBox(height: 10),
                    kpiInflation,
                  ],
                );
              }
              return Row(
                children: [
                  Expanded(child: kpiTracked),
                  const SizedBox(width: 10),
                  Expanded(child: kpiInflation),
                ],
              );
            },
          ),
        ],
      ),
    );
  }

  Widget _buildKpiTile(
    BuildContext context, {
    required String label,
    required String value,
    required String subtitle,
    Color? valueColor,
  }) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: ShellStyles.surfaceAlt(context),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: ShellStyles.border(context)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            label,
            style: TextStyle(
              color: ShellStyles.textMuted(context),
              fontSize: 11,
              fontWeight: FontWeight.w600,
            ),
          ),
          const SizedBox(height: 6),
          Text(
            value,
            style: TextStyle(
              color: valueColor ?? ShellStyles.textPrimary(context),
              fontSize: 20,
              fontWeight: FontWeight.w800,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            subtitle,
            style: TextStyle(
              color: ShellStyles.textMuted(context),
              fontSize: 11,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildTopSavingsMerchantsCard(
    BuildContext context,
    PriceWatchOverview overview,
  ) {
    final merchants = overview.topSavingsMerchants;
    if (merchants.isEmpty) return const SizedBox.shrink();
    final maxSaving = merchants.first.totalSavings;
    final successColor = ShellStyles.success(context);

    return AnalyticsSurfaceCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          AnalyticsSectionHeader(
            title: context.tr('price_watch_top_savings_title'),
            subtitle: context.tr('price_watch_top_savings_subtitle'),
          ),
          const SizedBox(height: 14),
          for (var i = 0; i < merchants.length; i++) ...[
            if (i > 0) const SizedBox(height: 12),
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        merchants[i].merchantName,
                        style: TextStyle(
                          color: ShellStyles.textPrimary(context),
                          fontSize: 14,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Text(
                      formatMoney(overview.currency, merchants[i].totalSavings),
                      style: TextStyle(
                        color: successColor,
                        fontSize: 14,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 6),
                ClipRRect(
                  borderRadius: BorderRadius.circular(6),
                  child: LinearProgressIndicator(
                    minHeight: 6,
                    value: maxSaving <= 0
                        ? 0
                        : (merchants[i].totalSavings / maxSaving).clamp(0, 1),
                    backgroundColor: ShellStyles.surfaceAlt(context),
                    valueColor: AlwaysStoppedAnimation<Color>(successColor),
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  context.tr(
                    'price_watch_store_discount_meta',
                    params: {
                      'items': merchants[i].discountedItemsCount.toString(),
                      'receipts': merchants[i].receiptsWithDiscountsCount
                          .toString(),
                    },
                  ),
                  style: TextStyle(
                    color: ShellStyles.textMuted(context),
                    fontSize: 11,
                  ),
                ),
              ],
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildMoversCard(BuildContext context, PriceWatchOverview overview) {
    final hasIncreases = overview.biggestIncreases.isNotEmpty;
    final hasDrops = overview.biggestDrops.isNotEmpty;
    if (!hasIncreases && !hasDrops) return const SizedBox.shrink();

    final visibleMovers = _moversMode == _MoversMode.increases
        ? overview.biggestIncreases
        : overview.biggestDrops;
    final accentTone = ShellStyles.accentTone(context);

    return AnalyticsSurfaceCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          AnalyticsSectionHeader(title: context.tr('price_watch_movers_title')),
          const SizedBox(height: 12),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              if (hasIncreases)
                ChoiceChip(
                  key: const ValueKey('price-watch-movers-increases'),
                  label: Text(context.tr('price_watch_movers_increases')),
                  selected: _moversMode == _MoversMode.increases,
                  selectedColor: accentTone.container,
                  labelStyle: TextStyle(
                    color: _moversMode == _MoversMode.increases
                        ? accentTone.foreground
                        : ShellStyles.textSecondary(context),
                    fontWeight: FontWeight.w700,
                    fontSize: 12,
                  ),
                  side: BorderSide(
                    color: _moversMode == _MoversMode.increases
                        ? accentTone.border
                        : ShellStyles.border(context),
                  ),
                  onSelected: (_) =>
                      setState(() => _moversMode = _MoversMode.increases),
                ),
              if (hasDrops)
                ChoiceChip(
                  key: const ValueKey('price-watch-movers-drops'),
                  label: Text(context.tr('price_watch_movers_drops')),
                  selected: _moversMode == _MoversMode.drops,
                  selectedColor: accentTone.container,
                  labelStyle: TextStyle(
                    color: _moversMode == _MoversMode.drops
                        ? accentTone.foreground
                        : ShellStyles.textSecondary(context),
                    fontWeight: FontWeight.w700,
                    fontSize: 12,
                  ),
                  side: BorderSide(
                    color: _moversMode == _MoversMode.drops
                        ? accentTone.border
                        : ShellStyles.border(context),
                  ),
                  onSelected: (_) =>
                      setState(() => _moversMode = _MoversMode.drops),
                ),
            ],
          ),
          const SizedBox(height: 10),
          for (var i = 0; i < visibleMovers.length; i++) ...[
            if (i > 0) Divider(height: 1, color: ShellStyles.border(context)),
            _buildMoverRow(context, visibleMovers[i], overview.currency),
          ],
        ],
      ),
    );
  }

  Widget _buildMoverRow(
    BuildContext context,
    PriceWatchItemSummary item,
    String currency,
  ) {
    final pct = item.priceChangePct ?? 0.0;
    final color = pct > 0
        ? ShellStyles.error(context)
        : ShellStyles.success(context);
    return InkWell(
      borderRadius: BorderRadius.circular(12),
      onTap: () => _openItemDetail(item),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 10),
        child: Row(
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    item.displayName,
                    style: TextStyle(
                      color: ShellStyles.textPrimary(context),
                      fontSize: 14,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    '${formatMoney(currency, item.firstUnitPrice)} → ${formatMoney(currency, item.latestUnitPrice)}',
                    style: TextStyle(
                      color: ShellStyles.textMuted(context),
                      fontSize: 12,
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(width: 8),
            PriceSparkline(
              values: item.sparklinePrices,
              color: color,
              width: 48,
              height: 22,
            ),
            const SizedBox(width: 10),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
              decoration: BoxDecoration(
                color: color.withValues(alpha: 0.14),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Text(
                formatSignedPercentage(pct),
                style: TextStyle(
                  color: color,
                  fontSize: 12,
                  fontWeight: FontWeight.w800,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSearchAndFilterControls(
    BuildContext context,
    PriceWatchOverview overview,
  ) {
    final accentTone = ShellStyles.accentTone(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        AnalyticsSectionHeader(
          title: context.tr('price_watch_items_heading'),
          subtitle: context.tr(
            'price_watch_items_count',
            params: {'count': overview.totalItems.toString()},
          ),
        ),
        const SizedBox(height: 12),
        TextField(
          key: const ValueKey('price-watch-search-field'),
          controller: _searchController,
          onChanged: _onSearchChanged,
          textInputAction: TextInputAction.search,
          decoration: InputDecoration(
            hintText: context.tr('price_watch_search_hint'),
            prefixIcon: Icon(
              AppIcons.search,
              size: 18,
              color: ShellStyles.textMuted(context),
            ),
            suffixIcon: _searchController.text.isNotEmpty
                ? IconButton(
                    icon: Icon(
                      AppIcons.x,
                      size: 18,
                      color: ShellStyles.textMuted(context),
                    ),
                    onPressed: () {
                      _searchController.clear();
                      _searchDebounce?.cancel();
                      setState(() {});
                      _loadOverview(showLoader: false);
                    },
                  )
                : null,
            filled: true,
            fillColor: ShellStyles.inputSurface(context),
            contentPadding: const EdgeInsets.symmetric(
              horizontal: 14,
              vertical: 12,
            ),
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(16),
              borderSide: BorderSide(color: ShellStyles.border(context)),
            ),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(16),
              borderSide: BorderSide(color: ShellStyles.border(context)),
            ),
          ),
        ),
        const SizedBox(height: 10),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            FilterChip(
              key: const ValueKey('price-watch-chip-repeated'),
              label: Text(context.tr('price_watch_filter_repeated')),
              selected: _repeatedOnly,
              selectedColor: accentTone.container,
              checkmarkColor: accentTone.foreground,
              labelStyle: TextStyle(
                color: _repeatedOnly
                    ? accentTone.foreground
                    : ShellStyles.textSecondary(context),
                fontSize: 12,
                fontWeight: FontWeight.w700,
              ),
              side: BorderSide(
                color: _repeatedOnly
                    ? accentTone.border
                    : ShellStyles.border(context),
              ),
              onSelected: (selected) {
                setState(() => _repeatedOnly = selected);
                _loadOverview(showLoader: false);
              },
            ),
            FilterChip(
              key: const ValueKey('price-watch-chip-discounted'),
              label: Text(context.tr('price_watch_filter_discounted')),
              selected: _discountedOnly,
              selectedColor: accentTone.container,
              checkmarkColor: accentTone.foreground,
              labelStyle: TextStyle(
                color: _discountedOnly
                    ? accentTone.foreground
                    : ShellStyles.textSecondary(context),
                fontSize: 12,
                fontWeight: FontWeight.w700,
              ),
              side: BorderSide(
                color: _discountedOnly
                    ? accentTone.border
                    : ShellStyles.border(context),
              ),
              onSelected: (selected) {
                setState(() => _discountedOnly = selected);
                _loadOverview(showLoader: false);
              },
            ),
            ActionChip(
              key: const ValueKey('price-watch-sort-button'),
              avatar: Icon(
                AppIcons.arrowDownUp,
                size: 14,
                color: ShellStyles.textPrimary(context),
              ),
              label: Text(
                '${context.tr('price_watch_sort_label')}: ${context.tr(_sortBy.labelKey)}',
                style: TextStyle(
                  color: ShellStyles.textPrimary(context),
                  fontSize: 12,
                  fontWeight: FontWeight.w700,
                ),
              ),
              backgroundColor: ShellStyles.surface(context),
              side: BorderSide(color: ShellStyles.border(context)),
              onPressed: _openSortSheet,
            ),
          ],
        ),
      ],
    );
  }

  Widget _buildItemCard(
    BuildContext context,
    PriceWatchItemSummary item,
    String currency,
  ) {
    final successColor = ShellStyles.success(context);
    final errorColor = ShellStyles.error(context);
    final pct = item.priceChangePct;
    final trendColor = pct == null
        ? ShellStyles.trendPalette(context).first
        : pct > 0
        ? errorColor
        : pct < 0
        ? successColor
        : ShellStyles.trendPalette(context).first;

    final categoryLabel = item.categoryCode != null || item.categoryName != null
        ? localizeCategoryByCode(
            context,
            code: item.categoryCode,
            fallbackName: item.categoryName,
          )
        : null;
    final categoryTone = categoryLabel != null
        ? ShellStyles.categoryTone(
            context,
            code: item.categoryCode,
            parentCode: item.parentCategoryCode,
            name: categoryLabel,
          )
        : null;

    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Material(
        color: ShellStyles.surface(context),
        borderRadius: BorderRadius.circular(20),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          key: ValueKey('price-watch-item-${item.itemKey}'),
          onTap: () => _openItemDetail(item),
          child: Container(
            padding: const EdgeInsets.all(16),
            decoration: ShellStyles.cardDecoration(
              context,
              radius: 20,
              color: Colors.transparent,
              withShadow: false,
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            item.displayName,
                            style: TextStyle(
                              color: ShellStyles.textPrimary(context),
                              fontSize: 15,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                          if (item.brandName != null ||
                              categoryLabel != null) ...[
                            const SizedBox(height: 6),
                            Wrap(
                              spacing: 6,
                              runSpacing: 4,
                              children: [
                                if (categoryLabel != null &&
                                    categoryTone != null)
                                  Container(
                                    padding: const EdgeInsets.symmetric(
                                      horizontal: 8,
                                      vertical: 3,
                                    ),
                                    decoration: BoxDecoration(
                                      color: categoryTone.container,
                                      borderRadius: BorderRadius.circular(8),
                                      border: Border.all(
                                        color: categoryTone.border,
                                      ),
                                    ),
                                    child: Text(
                                      categoryLabel,
                                      style: TextStyle(
                                        color: categoryTone.foreground,
                                        fontSize: 11,
                                        fontWeight: FontWeight.w700,
                                      ),
                                    ),
                                  ),
                                if (item.brandName != null)
                                  Text(
                                    item.brandName!,
                                    style: TextStyle(
                                      color: ShellStyles.textMuted(context),
                                      fontSize: 12,
                                      fontWeight: FontWeight.w600,
                                    ),
                                  ),
                              ],
                            ),
                          ],
                        ],
                      ),
                    ),
                    const SizedBox(width: 12),
                    Column(
                      crossAxisAlignment: CrossAxisAlignment.end,
                      children: [
                        Text(
                          _formatUnitPrice(
                            currency,
                            item.latestUnitPrice,
                            item.unit,
                          ),
                          style: TextStyle(
                            color: ShellStyles.textPrimary(context),
                            fontSize: 15,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                        if (pct != null) ...[
                          const SizedBox(height: 4),
                          Text(
                            formatSignedPercentage(pct),
                            style: TextStyle(
                              color: trendColor,
                              fontSize: 12,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                        ],
                      ],
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                Row(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    Expanded(
                      child: Wrap(
                        spacing: 10,
                        runSpacing: 6,
                        children: [
                          Text(
                            context.tr(
                              'price_watch_purchases_count',
                              params: {'count': item.purchaseCount.toString()},
                            ),
                            style: TextStyle(
                              color: ShellStyles.textMuted(context),
                              fontSize: 12,
                            ),
                          ),
                          if (item.cheapestMerchant != null &&
                              item.merchantCount > 1)
                            Text(
                              context.tr(
                                'price_watch_cheapest_at',
                                params: {'merchant': item.cheapestMerchant!},
                              ),
                              style: TextStyle(
                                color: successColor,
                                fontSize: 12,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          if (item.totalSavings > 0)
                            Text(
                              context.tr(
                                'price_watch_saved_amount',
                                params: {
                                  'amount': formatMoney(
                                    currency,
                                    item.totalSavings,
                                  ),
                                },
                              ),
                              style: TextStyle(
                                color: successColor,
                                fontSize: 12,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                        ],
                      ),
                    ),
                    if (item.sparklinePrices.length >= 2) ...[
                      const SizedBox(width: 8),
                      PriceSparkline(
                        values: item.sparklinePrices,
                        color: trendColor,
                        width: 56,
                        height: 22,
                      ),
                    ],
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final overview = _overview;
    return Scaffold(
      backgroundColor: ShellStyles.background(context),
      appBar: AppBar(
        title: Text(context.tr('price_watch_title')),
        centerTitle: false,
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 16),
            child: Center(child: _buildFilterAction()),
          ),
        ],
      ),
      body: _isLoading && overview == null
          ? AnalyticsLoadingState(label: context.tr('price_watch_loading'))
          : _error != null && overview == null
          ? AnalyticsErrorState(
              message: _error ?? context.tr('common_error'),
              onRetry: _loadOverview,
            )
          : overview == null
          ? const SizedBox.shrink()
          : RefreshIndicator(
              onRefresh: () => _loadOverview(showLoader: false),
              child: ListView(
                padding: EdgeInsets.fromLTRB(
                  16,
                  10,
                  16,
                  MediaQuery.of(context).padding.bottom + 32,
                ),
                children: [
                  if (_filters.period == PeriodFilter.custom &&
                      _filters.customRange?.start != null &&
                      _filters.customRange?.end != null) ...[
                    Align(
                      alignment: AlignmentDirectional.centerStart,
                      child: TextButton.icon(
                        onPressed: _openFilters,
                        icon: const Icon(AppIcons.calendarRange, size: 18),
                        label: Text(
                          formatLocalizedDateRange(
                            context,
                            _filters.customRange!.start!,
                            _filters.customRange!.end!,
                          ),
                        ),
                      ),
                    ),
                    const SizedBox(height: 6),
                  ],
                  if (overview.summary.totalUniqueItemsCount == 0 &&
                      !_hasActiveQueryOrToggle)
                    AnalyticsEmptyCard(
                      icon: AppIcons.chartLine,
                      title: context.tr('price_watch_empty_title'),
                      message: context.tr('price_watch_empty_body'),
                    )
                  else ...[
                    _buildSavingsHeroCard(context, overview),
                    if (overview.topSavingsMerchants.isNotEmpty) ...[
                      const SizedBox(height: 16),
                      _buildTopSavingsMerchantsCard(context, overview),
                    ],
                    if (overview.biggestIncreases.isNotEmpty ||
                        overview.biggestDrops.isNotEmpty) ...[
                      const SizedBox(height: 16),
                      _buildMoversCard(context, overview),
                    ],
                    const SizedBox(height: 20),
                    _buildSearchAndFilterControls(context, overview),
                    const SizedBox(height: 14),
                    if (_items.isEmpty)
                      AnalyticsEmptyCard(
                        icon: AppIcons.search,
                        title: context.tr('price_watch_no_matches_title'),
                        message: context.tr('price_watch_no_matches_body'),
                      )
                    else ...[
                      for (final item in _items)
                        _buildItemCard(context, item, overview.currency),
                      if (overview.hasMore)
                        Padding(
                          padding: const EdgeInsets.only(top: 4),
                          child: OutlinedButton(
                            key: const ValueKey('price-watch-load-more'),
                            onPressed: _isLoadingMore
                                ? null
                                : () => _loadOverview(
                                    showLoader: false,
                                    append: true,
                                  ),
                            child: _isLoadingMore
                                ? const SizedBox(
                                    width: 18,
                                    height: 18,
                                    child: CircularProgressIndicator(
                                      strokeWidth: 2,
                                    ),
                                  )
                                : Text(context.tr('price_watch_load_more')),
                          ),
                        ),
                    ],
                  ],
                ],
              ),
            ),
    );
  }
}
