/* ==========================================================================
   Travel Go — Interactive Frontend Logic (Vanilla ES6+)
   Connects every UI control, filter, booking workflow, and admin action
   directly to the Flask REST APIs.
   ========================================================================== */

(function () {
  'use strict';

  // ---------------- Utility Helpers ----------------
  function $(id) { return document.getElementById(id); }

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtCurrency(val) {
    const n = Number(val || 0);
    return '$' + n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtPriceShort(val) {
    return '$' + Number(val || 0).toLocaleString('en-US', { maximumFractionDigits: 0 });
  }

  function showToast(message, type = 'info') {
    const container = $('toastContainer');
    if (!container) return;
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transform = 'translateY(10px)';
      setTimeout(() => el.remove(), 220);
    }, 3800);
  }

  async function apiFetch(url, options = {}) {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, options.headers || {});
    const res = await fetch(url, Object.assign({}, options, { headers }));
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  window.copyPromo = function (code) {
    if (navigator.clipboard) {
      navigator.clipboard.writeText(code).catch(() => {});
    }
    showToast(`Promo code ${code} copied to clipboard!`, 'success');
  };

  function openModal(id) { const el = $(id); if (el) el.classList.remove('hidden'); }
  function closeModal(id) { const el = $(id); if (el) el.classList.add('hidden'); }

  // ---------------- Global Navigation & Drawer ----------------
  function initGlobalUI() {
    // Mobile nav toggle
    const mobileBtn = $('mobileMenuBtn');
    const navLinks = $('navLinks');
    if (mobileBtn && navLinks) {
      mobileBtn.addEventListener('click', () => navLinks.classList.toggle('open'));
    }

    // User dropdown
    const userMenuBtn = $('userMenuBtn');
    const userDropdown = $('userDropdown');
    if (userMenuBtn && userDropdown) {
      userMenuBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const isHidden = userDropdown.classList.toggle('hidden');
        userMenuBtn.setAttribute('aria-expanded', String(!isHidden));
      });
      document.addEventListener('click', () => userDropdown.classList.add('hidden'));
    }

    // Logout
    const logoutBtn = $('logoutBtn');
    if (logoutBtn) {
      logoutBtn.addEventListener('click', async () => {
        try {
          await apiFetch('/api/auth/logout', { method: 'POST' });
          window.location.href = '/';
        } catch (err) {
          showToast(err.message, 'error');
        }
      });
    }

    // Modal close buttons
    document.querySelectorAll('[data-close-modal]').forEach((btn) => {
      btn.addEventListener('click', () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll('.modal-backdrop').forEach((backdrop) => {
      backdrop.addEventListener('click', (e) => {
        if (e.target === backdrop) backdrop.classList.add('hidden');
      });
    });

    // Notifications Drawer
    const openNotifBtn = $('openNotifBtn');
    const drawerTriggerMenu = $('drawerTriggerMenu');
    const closeNotifBtn = $('closeNotifBtn');
    const notifBackdrop = $('notifBackdrop');
    const markAllReadBtn = $('markAllReadBtn');

    function openNotifDrawer() {
      $('notifDrawer')?.classList.remove('hidden');
      notifBackdrop?.classList.remove('hidden');
      loadNotifications();
    }
    function closeNotifDrawer() {
      $('notifDrawer')?.classList.add('hidden');
      notifBackdrop?.classList.add('hidden');
    }

    if (openNotifBtn) openNotifBtn.addEventListener('click', openNotifDrawer);
    if (drawerTriggerMenu) drawerTriggerMenu.addEventListener('click', openNotifDrawer);
    if (closeNotifBtn) closeNotifBtn.addEventListener('click', closeNotifDrawer);
    if (notifBackdrop) notifBackdrop.addEventListener('click', closeNotifDrawer);
    if (markAllReadBtn) {
      markAllReadBtn.addEventListener('click', async () => {
        try {
          await apiFetch('/api/notifications/read-all', { method: 'POST' });
          updateUnreadBadge(0);
          loadNotifications();
          showToast('All alerts marked as read.', 'success');
        } catch (err) {
          showToast(err.message, 'error');
        }
      });
    }

    // Hero Search Widget
    const heroTabs = $('heroTabs');
    if (heroTabs) {
      heroTabs.querySelectorAll('.search-tab').forEach((tab) => {
        tab.addEventListener('click', () => {
          heroTabs.querySelectorAll('.search-tab').forEach((t) => t.classList.remove('active'));
          tab.classList.add('active');
          $('heroCategory').value = tab.dataset.category;
        });
      });
    }
    const heroSearchForm = $('heroSearchForm');
    if (heroSearchForm) {
      heroSearchForm.addEventListener('submit', (e) => {
        e.preventDefault();
        const params = new URLSearchParams();
        const cat = $('heroCategory').value;
        const q = $('heroQuery').value.trim();
        const origin = $('heroOrigin').value.trim();
        if (cat && cat !== 'all') params.set('category', cat);
        if (q) params.set('q', q);
        if (origin) params.set('origin', origin);
        window.location.href = `/explore?${params.toString()}`;
      });
    }

    // Bind wishlist buttons globally via delegation
    document.addEventListener('click', async (e) => {
      const btn = e.target.closest('[data-wishlist-btn]');
      if (!btn) return;
      if (!window.TRAVELGO_USER) {
        showToast('Please sign in to save trips to your wishlist.', 'info');
        setTimeout(() => { window.location.href = `/auth?next=${encodeURIComponent(window.location.pathname)}`; }, 700);
        return;
      }
      const listingId = btn.dataset.wishlistBtn;
      try {
        const res = await apiFetch(`/api/auth/wishlist/${listingId}`, { method: 'POST' });
        window.TRAVELGO_USER.saved_listings = res.saved_listings;
        const saved = res.action === 'saved';
        if (btn.dataset.wishlistLabel === 'true') {
          btn.textContent = saved ? '♥ Saved in Wishlist' : '♡ Save to Wishlist';
          btn.classList.toggle('btn-danger', saved);
        } else {
          btn.classList.toggle('saved', saved);
          const svg = btn.querySelector('svg');
          if (svg) svg.setAttribute('fill', saved ? 'currentColor' : 'none');
        }
        showToast(saved ? 'Saved to your wishlist!' : 'Removed from wishlist.', 'success');
      } catch (err) {
        showToast(err.message, 'error');
      }
    });
  }

  function updateUnreadBadge(count) {
    const badge = $('navNotifBadge');
    if (!badge) return;
    badge.textContent = count;
    badge.classList.toggle('hidden', !count || count <= 0);
  }

  async function loadNotifications() {
    const body = $('notifDrawerBody');
    if (!body) return;
    try {
      const data = await apiFetch('/api/notifications');
      updateUnreadBadge(data.unread_count);
      if (!data.notifications.length) {
        body.innerHTML = '<div class="empty-state"><p>No travel alerts yet.</p></div>';
        return;
      }
      body.innerHTML = data.notifications.map((n) => `
        <div class="notif-item ${n.is_read ? '' : 'unread'}">
          <div style="display:flex; justify-content:space-between; gap:8px; margin-bottom:4px;">
            <span class="badge ${n.channel === 'SNS' ? 'badge-confirmed' : 'badge-checked_in'}" style="font-size:0.65rem;">
              ${escapeHtml(n.event_type.replace(/_/g, ' '))}
            </span>
            <small>${escapeHtml((n.created_at || '').slice(0, 16).replace('T', ' '))}</small>
          </div>
          <strong style="display:block; font-size:0.9rem; color:var(--ocean-900); margin-bottom:4px;">${escapeHtml(n.subject)}</strong>
          <p style="margin:0 0 6px; font-size:0.83rem; color:var(--text-muted);">${escapeHtml(n.message)}</p>
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <small>${escapeHtml(n.delivery_status)} · ${escapeHtml(n.sns_message_id)}</small>
            ${!n.is_read ? `<button type="button" class="btn btn-outline btn-sm" style="padding:3px 9px; font-size:0.72rem;" onclick="window.markNotifRead('${escapeHtml(n.notification_id)}')">Mark Read</button>` : ''}
          </div>
        </div>
      `).join('');
    } catch (err) {
      body.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
    }
  }

  window.markNotifRead = async function (notifId) {
    try {
      await apiFetch(`/api/notifications/${notifId}/read`, { method: 'POST' });
      loadNotifications();
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  // ---------------- Listing Card Renderer ----------------
  function renderListingCard(item) {
    const saved = window.TRAVELGO_USER && (window.TRAVELGO_USER.saved_listings || []).includes(item.listing_id);
    const unit = item.category === 'hotel' ? '/ night' : '/ traveler';
    const highlights = (item.highlights || []).slice(0, 3).map((h) => `<span class="chip">${escapeHtml(h)}</span>`).join('');
    const oldPrice = item.original_price && item.original_price > item.price
      ? `<span class="price-old">${fmtPriceShort(item.original_price)}</span>` : '';
    const statusBadge = item.available_units === 0
      ? '<span class="badge badge-sold_out">Sold Out</span>'
      : (item.is_featured ? '<span class="badge badge-featured">Top Pick</span>' : '');

    return `
      <article class="card">
        <div class="card-media">
          <a href="/listing/${encodeURIComponent(item.listing_id)}">
            <img src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.title)}" loading="lazy" />
          </a>
          <div class="card-badges">
            <span class="badge badge-${escapeHtml(item.category)}">${escapeHtml(item.category)}</span>
            ${statusBadge}
          </div>
          <button type="button" class="heart-btn ${saved ? 'saved' : ''}" data-wishlist-btn="${escapeHtml(item.listing_id)}" aria-label="Save to wishlist">
            <svg width="17" height="17" viewBox="0 0 24 24" fill="${saved ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2">
              <path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/>
            </svg>
          </button>
        </div>
        <div class="card-body">
          <div class="card-meta-row">
            <span>${escapeHtml(item.provider)}</span>
            <span class="rating-pill">★ ${Number(item.rating || 0).toFixed(1)}</span>
          </div>
          <h3 class="card-title"><a href="/listing/${encodeURIComponent(item.listing_id)}">${escapeHtml(item.title)}</a></h3>
          <div class="card-route">${escapeHtml(item.destination)}${item.country ? ', ' + escapeHtml(item.country) : ''} · ${Number(item.available_units)} left</div>
          <div class="chip-row">${highlights}</div>
          <div class="card-footer">
            <div class="price-block">${oldPrice}<span class="price-now">${fmtPriceShort(item.price)}</span> <span class="price-unit">${unit}</span></div>
            <a href="/listing/${encodeURIComponent(item.listing_id)}" class="btn btn-primary btn-sm">View & Book</a>
          </div>
        </div>
      </article>`;
  }

  // ---------------- Explore Page ----------------
  window.initExplorePage = function () {
    const grid = $('exploreGrid');
    const empty = $('exploreEmpty');
    const countEl = $('resultsCount');
    const catSelect = $('filterCategory');
    const qInput = $('filterQuery');
    const originInput = $('filterOrigin');
    const priceInput = $('filterMaxPrice');
    const priceLabel = $('maxPriceLabel');
    const ratingSelect = $('filterMinRating');
    const sortSelect = $('sortSelect');

    function syncQuickTabs(cat) {
      document.querySelectorAll('#exploreQuickTabs .pill-tab').forEach((t) => {
        t.classList.toggle('active', t.dataset.cat === cat);
      });
    }

    async function fetchListings() {
      const params = new URLSearchParams();
      if (catSelect.value && catSelect.value !== 'all') params.set('category', catSelect.value);
      if (qInput.value.trim()) params.set('q', qInput.value.trim());
      if (originInput.value.trim()) params.set('origin', originInput.value.trim());
      if (priceInput.value) params.set('max_price', priceInput.value);
      if (ratingSelect.value) params.set('min_rating', ratingSelect.value);
      if (sortSelect.value) params.set('sort', sortSelect.value);

      countEl.textContent = 'Searching cloud inventory…';
      try {
        const data = await apiFetch(`/api/listings?${params.toString()}`);
        countEl.textContent = `${data.total} travel option${data.total === 1 ? '' : 's'} found`;
        if (!data.listings.length) {
          grid.innerHTML = '';
          empty.classList.remove('hidden');
        } else {
          empty.classList.add('hidden');
          grid.innerHTML = data.listings.map(renderListingCard).join('');
        }
      } catch (err) {
        countEl.textContent = 'Error loading results';
        showToast(err.message, 'error');
      }
    }

    priceInput.addEventListener('input', () => {
      priceLabel.textContent = fmtPriceShort(priceInput.value);
    });
    catSelect.addEventListener('change', () => { syncQuickTabs(catSelect.value); fetchListings(); });
    sortSelect.addEventListener('change', fetchListings);
    ratingSelect.addEventListener('change', fetchListings);
    $('applyFiltersBtn').addEventListener('click', fetchListings);
    qInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') fetchListings(); });
    originInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') fetchListings(); });

    function resetAll() {
      catSelect.value = 'all';
      qInput.value = '';
      originInput.value = '';
      priceInput.value = '3000';
      priceLabel.textContent = '$3,000';
      ratingSelect.value = '';
      sortSelect.value = 'featured';
      syncQuickTabs('all');
      fetchListings();
    }
    $('resetFiltersBtn').addEventListener('click', resetAll);
    $('emptyResetBtn').addEventListener('click', resetAll);

    document.querySelectorAll('#exploreQuickTabs .pill-tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        catSelect.value = tab.dataset.cat;
        syncQuickTabs(tab.dataset.cat);
        fetchListings();
      });
    });

    fetchListings();
  };

  // ---------------- Listing Detail & Booking Page ----------------
  window.initDetailPage = function () {
    const form = $('bookingForm');
    if (form) {
      const listingId = form.dataset.listingId;
      const category = form.dataset.category;
      const startEl = $('bkStartDate');
      const endEl = $('bkEndDate');
      const qtyEl = $('bkQuantity');
      const tierEl = $('bkTier');
      const promoEl = $('bkPromo');
      const promoStatus = $('promoStatus');
      const errBox = $('bookingError');

      // Ensure sensible default checkout date for hotels (+3 nights)
      if (category === 'hotel' && startEl.value && !endEl.value) {
        const d = new Date(startEl.value);
        d.setDate(d.getDate() + 3);
        endEl.value = d.toISOString().slice(0, 10);
      }

      async function refreshQuote(showPromoToast = false) {
        errBox.classList.add('hidden');
        try {
          const payload = {
            listing_id: listingId,
            quantity: Number(qtyEl.value || 1),
            tier_option: tierEl.value,
            start_date: startEl.value,
            end_date: endEl.value,
            promo_code: promoEl.value.trim().toUpperCase(),
          };
          const { quote } = await apiFetch('/api/bookings/quote', {
            method: 'POST',
            body: JSON.stringify(payload),
          });
          $('qBase').textContent = fmtCurrency(quote.base_amount);
          $('qTax').textContent = fmtCurrency(quote.taxes_fees);
          $('qTotal').textContent = fmtCurrency(quote.total_amount);
          const dRow = $('qDiscountRow');
          if (quote.discount_amount > 0) {
            dRow.classList.remove('hidden');
            $('qDiscount').textContent = '-' + fmtCurrency(quote.discount_amount);
            promoStatus.textContent = quote.promo_message;
            promoStatus.style.color = 'var(--emerald-600)';
            if (showPromoToast) showToast(quote.promo_message, 'success');
          } else {
            dRow.classList.add('hidden');
            promoStatus.textContent = '';
          }
        } catch (err) {
          if (showPromoToast || promoEl.value.trim()) {
            promoStatus.textContent = err.message;
            promoStatus.style.color = 'var(--rose-600)';
          } else {
            errBox.textContent = err.message;
            errBox.classList.remove('hidden');
          }
        }
      }

      [startEl, endEl, qtyEl, tierEl].forEach((el) => el?.addEventListener('change', () => refreshQuote(false)));
      $('applyPromoBtn')?.addEventListener('click', () => refreshQuote(true));
      refreshQuote(false);

      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = $('confirmBookingBtn');
        if (!btn) return;
        errBox.classList.add('hidden');
        btn.disabled = true;
        btn.textContent = 'Confirming reservation…';

        try {
          const res = await apiFetch('/api/bookings', {
            method: 'POST',
            body: JSON.stringify({
              listing_id: listingId,
              quantity: Number(qtyEl.value || 1),
              tier_option: tierEl.value,
              start_date: startEl.value,
              end_date: endEl.value,
              promo_code: promoEl.value.trim().toUpperCase(),
              payment_method: $('bkPayment').value,
              special_requests: $('bkRequests').value.trim(),
            }),
          });
          showToast(res.message, 'success');
          setTimeout(() => { window.location.href = '/bookings'; }, 900);
        } catch (err) {
          errBox.textContent = err.message;
          errBox.classList.remove('hidden');
          btn.disabled = false;
          btn.textContent = 'Confirm & Reserve Trip';
        }
      });
    }

    // Review Form
    const reviewForm = $('reviewForm');
    if (reviewForm) {
      reviewForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const lid = reviewForm.dataset.listingId;
        try {
          const res = await apiFetch(`/api/listings/${lid}/reviews`, {
            method: 'POST',
            body: JSON.stringify({
              rating: Number($('revRating').value),
              title: $('revTitle').value.trim(),
              comment: $('revComment').value.trim(),
            }),
          });
          const noMsg = $('noReviewsMsg');
          if (noMsg) noMsg.remove();
          const stars = '★'.repeat(res.review.rating);
          const itemHtml = `
            <div class="review-item">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
                <strong>${escapeHtml(res.review.title)}</strong>
                <span class="rating-pill">${stars}</span>
              </div>
              <p style="margin:6px 0; color:var(--text-muted); font-size:0.92rem;">${escapeHtml(res.review.comment)}</p>
              <small class="text-subtle">By ${escapeHtml(res.review.user_name)} · Traveled ${escapeHtml(res.review.travel_date)}</small>
            </div>`;
          $('reviewsList').insertAdjacentHTML('afterbegin', itemHtml);
          $('reviewAvgDisplay').textContent = `★ ${Number(res.listing_rating).toFixed(1)} · ${res.review_count} reviews`;
          reviewForm.reset();
          showToast('Thank you! Your review has been posted.', 'success');
        } catch (err) {
          showToast(err.message, 'error');
        }
      });
    }
  };

  // ---------------- My Trips / Bookings Page ----------------
  window.initBookingsPage = function () {
    const container = $('tripsContainer');
    const wishlistContainer = $('wishlistContainer');
    let allBookings = [];
    let activeTab = 'all';

    async function loadBookings() {
      try {
        const data = await apiFetch('/api/bookings');
        allBookings = data.bookings || [];
        renderBookings();
      } catch (err) {
        container.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
      }
    }

    async function loadWishlist() {
      try {
        const data = await apiFetch('/api/listings?saved=1');
        if (!data.listings.length) {
          wishlistContainer.innerHTML = '<div class="empty-state" style="grid-column:1/-1;"><h3>Your wishlist is empty</h3><p>Tap the heart icon on any flight, hotel, or package to save it for later.</p><a href="/explore" class="btn btn-primary btn-sm">Explore Trips</a></div>';
        } else {
          wishlistContainer.innerHTML = data.listings.map(renderListingCard).join('');
        }
      } catch (err) {
        showToast(err.message, 'error');
      }
    }

    function renderBookings() {
      if (activeTab === 'wishlist') {
        container.classList.add('hidden');
        wishlistContainer.classList.remove('hidden');
        loadWishlist();
        return;
      }
      wishlistContainer.classList.add('hidden');
      container.classList.remove('hidden');

      const filtered = activeTab === 'all'
        ? allBookings
        : allBookings.filter((b) => b.booking_status === activeTab);

      if (!filtered.length) {
        container.innerHTML = `
          <div class="empty-state">
            <h3 style="margin:0 0 8px; color:var(--ocean-900);">No ${activeTab === 'all' ? '' : activeTab.replace('_', ' ')} bookings yet</h3>
            <p style="margin:0 0 16px;">Start planning your next getaway across flights, hotels, and packages.</p>
            <a href="/explore" class="btn btn-primary btn-sm">Browse Deals</a>
          </div>`;
        return;
      }

      container.innerHTML = filtered.map((b) => {
        const canModify = b.booking_status === 'confirmed' || b.booking_status === 'checked_in';
        return `
          <div class="trip-card">
            <img src="${escapeHtml(b.image_url)}" alt="${escapeHtml(b.listing_title)}" class="trip-thumb" />
            <div class="trip-body">
              <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-bottom:6px;">
                <span class="badge badge-${escapeHtml(b.category)}">${escapeHtml(b.category)}</span>
                <span class="badge badge-${escapeHtml(b.booking_status)}">${escapeHtml(b.booking_status.replace('_', ' '))}</span>
                <span class="pnr-chip">PNR: ${escapeHtml(b.pnr_code)}</span>
              </div>
              <h3 style="margin:4px 0; font-size:1.12rem; color:var(--ocean-900);">${escapeHtml(b.listing_title)}</h3>
              <p class="text-muted" style="margin:0 0 8px; font-size:0.88rem;">
                ${escapeHtml(b.provider)} · Ref: <strong>${escapeHtml(b.booking_id)}</strong>
              </p>
              <div class="chip-row" style="margin-bottom:0;">
                <span class="chip">📅 ${escapeHtml(b.start_date)}${b.end_date ? ' → ' + escapeHtml(b.end_date) : ''}</span>
                <span class="chip">👥 ${Number(b.quantity)} unit(s) · ${escapeHtml(b.tier_option)}</span>
                <span class="chip">💳 ${escapeHtml(b.payment_status.replace('_', ' '))}</span>
              </div>
            </div>
            <div class="trip-side">
              <div style="text-align:right;">
                <div class="text-subtle" style="font-size:0.74rem; text-transform:uppercase; font-weight:700;">Total</div>
                <div style="font-size:1.38rem; font-weight:800; color:var(--ocean-900);">${fmtCurrency(b.total_amount)}</div>
                ${b.refund_amount ? `<small class="text-teal">Refund: ${fmtCurrency(b.refund_amount)}</small>` : ''}
              </div>
              <div style="display:flex; gap:7px; flex-wrap:wrap; justify-content:flex-end; margin-top:12px;">
                <button type="button" class="btn btn-outline btn-sm" onclick="window.openReceipt('${escapeHtml(b.booking_id)}')">E-Ticket</button>
                ${canModify ? `<button type="button" class="btn btn-ocean btn-sm" onclick="window.openModifyModal('${escapeHtml(b.booking_id)}')">Modify</button>` : ''}
                ${canModify ? `<button type="button" class="btn btn-danger btn-sm" onclick="window.openCancelModal('${escapeHtml(b.booking_id)}')">Cancel</button>` : ''}
              </div>
            </div>
          </div>`;
      }).join('');
    }

    document.querySelectorAll('#tripsTabs .pill-tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        document.querySelectorAll('#tripsTabs .pill-tab').forEach((t) => t.classList.remove('active'));
        tab.classList.add('active');
        activeTab = tab.dataset.tab;
        renderBookings();
      });
    });

    window.openModifyModal = function (bookingId) {
      const b = allBookings.find((x) => x.booking_id === bookingId);
      if (!b) return;
      $('modBookingId').value = b.booking_id;
      $('modListingLabel').textContent = `${b.listing_title} (PNR: ${b.pnr_code})`;
      $('modStartDate').value = b.start_date;
      $('modEndDate').value = b.end_date || '';
      $('modQuantity').value = b.quantity;
      $('modTier').value = b.tier_option;
      $('modRequests').value = b.special_requests || '';
      $('modError').classList.add('hidden');
      openModal('modifyModal');
    };

    $('modifyBookingForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const id = $('modBookingId').value;
      const errBox = $('modError');
      errBox.classList.add('hidden');
      try {
        const res = await apiFetch(`/api/bookings/${id}`, {
          method: 'PUT',
          body: JSON.stringify({
            start_date: $('modStartDate').value,
            end_date: $('modEndDate').value,
            quantity: Number($('modQuantity').value),
            tier_option: $('modTier').value.trim(),
            special_requests: $('modRequests').value.trim(),
          }),
        });
        closeModal('modifyModal');
        showToast(res.message, 'success');
        loadBookings();
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove('hidden');
      }
    });

    window.openCancelModal = async function (bookingId) {
      $('cancelBookingId').value = bookingId;
      const b = allBookings.find((x) => x.booking_id === bookingId);
      $('cancelSummaryText').textContent = b ? `Cancel ${b.listing_title} (Ref: ${b.booking_id})? Your seat/room inventory will be released immediately.` : '';
      try {
        const data = await apiFetch(`/api/bookings/${bookingId}`);
        $('cancelPolicyLabel').textContent = data.refund_estimate.policy;
        $('cancelRefundAmt').textContent = fmtCurrency(data.refund_estimate.amount);
      } catch (_) {}
      openModal('cancelModal');
    };

    $('confirmCancelBtn').addEventListener('click', async () => {
      const id = $('cancelBookingId').value;
      try {
        const res = await apiFetch(`/api/bookings/${id}/cancel`, { method: 'POST' });
        closeModal('cancelModal');
        showToast(res.message, 'success');
        loadBookings();
      } catch (err) {
        showToast(err.message, 'error');
      }
    });

    window.openReceipt = function (bookingId) {
      const b = allBookings.find((x) => x.booking_id === bookingId);
      if (!b) return;
      $('receiptContent').innerHTML = `
        <div style="border:2px solid var(--ocean-900); border-radius:16px; overflow:hidden;">
          <div style="background:linear-gradient(120deg, var(--ocean-900), var(--teal-600)); color:#fff; padding:20px 24px; display:flex; justify-content:space-between; align-items:center;">
            <div>
              <div style="font-size:0.74rem; text-transform:uppercase; opacity:0.85;">Travel Go Electronic Ticket</div>
              <strong style="font-size:1.3rem;">${escapeHtml(b.listing_title)}</strong>
            </div>
            <div style="text-align:right;">
              <div style="font-size:0.72rem; opacity:0.8;">PNR</div>
              <strong style="font-family:monospace; font-size:1.3rem; color:#fde68a;">${escapeHtml(b.pnr_code)}</strong>
            </div>
          </div>
          <div style="padding:20px 24px;">
            <div class="meta-kv-grid" style="margin-top:0;">
              <div class="meta-kv"><span>Booking Ref</span><strong>${escapeHtml(b.booking_id)}</strong></div>
              <div class="meta-kv"><span>Status</span><strong>${escapeHtml(b.booking_status.replace('_', ' ').toUpperCase())}</strong></div>
              <div class="meta-kv"><span>Traveler</span><strong>${escapeHtml(b.user_name)}</strong></div>
              <div class="meta-kv"><span>Provider</span><strong>${escapeHtml(b.provider)}</strong></div>
              <div class="meta-kv"><span>Start Date</span><strong>${escapeHtml(b.start_date)}</strong></div>
              <div class="meta-kv"><span>End Date</span><strong>${escapeHtml(b.end_date || 'One-way')}</strong></div>
              <div class="meta-kv"><span>Tier / Class</span><strong>${escapeHtml(b.tier_option)}</strong></div>
              <div class="meta-kv"><span>Quantity</span><strong>${Number(b.quantity)}</strong></div>
            </div>
            <div class="quote-box" style="margin-top:18px;">
              <div class="quote-row"><span>Base Amount</span><strong>${fmtCurrency(b.base_amount)}</strong></div>
              <div class="quote-row"><span>Discount ${b.promo_code ? '(' + escapeHtml(b.promo_code) + ')' : ''}</span><strong>-${fmtCurrency(b.discount_amount)}</strong></div>
              <div class="quote-row"><span>Taxes & Fees</span><strong>${fmtCurrency(b.taxes_fees)}</strong></div>
              <div class="quote-row total"><span>Total Paid (${escapeHtml(b.payment_method)})</span><span>${fmtCurrency(b.total_amount)}</span></div>
            </div>
            ${b.special_requests ? `<p class="text-muted" style="font-size:0.84rem; margin-bottom:0;"><strong>Requests:</strong> ${escapeHtml(b.special_requests)}</p>` : ''}
          </div>
        </div>`;
      openModal('receiptModal');
    };

    if (window.location.hash === '#wishlist') {
      document.querySelector('[data-tab="wishlist"]')?.click();
    }
    loadBookings();
  };

  // ---------------- Admin Console Page ----------------
  window.initAdminPage = function () {
    let adminListings = [];

    async function loadStats() {
      const data = await apiFetch('/api/admin/stats');
      $('kpiRevenue').textContent = fmtPriceShort(data.kpis.total_revenue);
      $('kpiBookings').textContent = data.kpis.total_bookings;
      $('kpiAvg').textContent = `Avg value: ${fmtCurrency(data.kpis.avg_booking_value)}`;
      $('kpiListings').textContent = data.kpis.total_listings;
      $('kpiNotifs').textContent = data.kpis.notifications_sent;
      $('kpiUsers').textContent = `${data.kpis.total_users} registered users`;

      const revs = data.revenue_by_category;
      const maxRev = Math.max(revs.flight || 0, revs.hotel || 0, revs.package || 0, 1);
      $('revBars').innerHTML = ['flight', 'hotel', 'package'].map((cat) => {
        const val = revs[cat] || 0;
        const pct = Math.round((val / maxRev) * 100);
        return `
          <div class="bar-row">
            <div class="bar-row-head"><span style="text-transform:capitalize;">${cat}s (${data.bookings_by_category[cat] || 0})</span><span>${fmtCurrency(val)}</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
          </div>`;
      }).join('');

      const low = data.low_inventory || [];
      $('lowInvList').innerHTML = low.length
        ? low.map((i) => `<span class="chip" style="background:var(--coral-50); color:var(--coral-600);">${escapeHtml(i.title)}: ${i.available_units} left</span>`).join('')
        : '<span class="chip" style="background:var(--emerald-50); color:var(--emerald-600);">All listings well stocked</span>';
    }

    async function loadBookings() {
      const data = await apiFetch('/api/bookings?scope=all');
      const body = $('adminBookingsBody');
      if (!data.bookings.length) {
        body.innerHTML = '<tr><td colspan="6" class="text-muted">No bookings yet.</td></tr>';
        return;
      }
      body.innerHTML = data.bookings.map((b) => `
        <tr>
          <td><strong>${escapeHtml(b.booking_id)}</strong><br/><span class="pnr-chip">${escapeHtml(b.pnr_code)}</span></td>
          <td>${escapeHtml(b.user_name)}<br/><small class="text-subtle">${escapeHtml(b.user_email)}</small></td>
          <td><strong>${escapeHtml(b.listing_title)}</strong><br/><small class="text-subtle">${escapeHtml(b.category)} · ${escapeHtml(b.tier_option)}</small></td>
          <td>${escapeHtml(b.start_date)}<br/><small class="text-subtle">${Number(b.quantity)} unit(s)</small></td>
          <td><strong>${fmtCurrency(b.total_amount)}</strong></td>
          <td>
            <select class="select" style="width:auto; padding:6px 10px; font-size:0.82rem;" onchange="window.adminUpdateBookingStatus('${escapeHtml(b.booking_id)}', this.value)">
              ${['confirmed', 'checked_in', 'completed', 'cancelled'].map((st) => `<option value="${st}" ${b.booking_status === st ? 'selected' : ''}>${st.replace('_', ' ')}</option>`).join('')}
            </select>
          </td>
        </tr>`).join('');
    }

    async function loadListings() {
      const data = await apiFetch('/api/listings?include_archived=1');
      adminListings = data.listings || [];
      const body = $('adminListingsBody');
      body.innerHTML = adminListings.map((l) => `
        <tr>
          <td><strong>${escapeHtml(l.listing_id)}</strong><br/><span class="badge badge-${escapeHtml(l.category)}">${escapeHtml(l.category)}</span></td>
          <td><strong>${escapeHtml(l.title)}</strong><br/><small class="text-subtle">${escapeHtml(l.provider)}</small></td>
          <td>${escapeHtml(l.destination)}</td>
          <td><strong>${fmtPriceShort(l.price)}</strong></td>
          <td>${Number(l.available_units)} / ${Number(l.total_units)}</td>
          <td><span class="badge badge-${l.status === 'active' ? 'confirmed' : 'cancelled'}">${escapeHtml(l.status)}</span></td>
          <td style="white-space:nowrap;">
            <button type="button" class="btn btn-outline btn-sm" onclick="window.openEditListing('${escapeHtml(l.listing_id)}')">Edit</button>
            <button type="button" class="btn btn-danger btn-sm" onclick="window.deleteListing('${escapeHtml(l.listing_id)}')">Delete</button>
          </td>
        </tr>`).join('');
    }

    window.adminUpdateBookingStatus = async function (bookingId, status) {
      try {
        await apiFetch(`/api/bookings/${bookingId}/status`, {
          method: 'PATCH',
          body: JSON.stringify({ status }),
        });
        showToast(`Booking ${bookingId} updated to ${status.replace('_', ' ')}`, 'success');
        loadStats();
        loadListings();
      } catch (err) {
        showToast(err.message, 'error');
        loadBookings();
      }
    };

    window.deleteListing = async function (listingId) {
      if (!confirm(`Delete listing ${listingId}?`)) return;
      try {
        await apiFetch(`/api/listings/${listingId}`, { method: 'DELETE' });
        showToast('Listing deleted.', 'success');
        loadListings();
        loadStats();
      } catch (err) {
        showToast(err.message, 'error');
      }
    };

    $('openNewListingBtn').addEventListener('click', () => {
      $('listingModalTitle').textContent = 'Add New Travel Listing';
      $('listingForm').reset();
      $('lstId').value = '';
      $('lstError').classList.add('hidden');
      openModal('listingModal');
    });

    window.openEditListing = function (listingId) {
      const l = adminListings.find((x) => x.listing_id === listingId);
      if (!l) return;
      $('listingModalTitle').textContent = `Edit ${l.listing_id}`;
      $('lstId').value = l.listing_id;
      $('lstCategory').value = l.category;
      $('lstProvider').value = l.provider;
      $('lstTitle').value = l.title;
      $('lstOrigin').value = l.origin || '';
      $('lstDestination').value = l.destination;
      $('lstCountry').value = l.country || '';
      $('lstPrice').value = l.price;
      $('lstAvail').value = l.available_units;
      $('lstTotal').value = l.total_units;
      $('lstDescription').value = l.description || '';
      $('lstHighlights').value = (l.highlights || []).join(', ');
      $('lstImage').value = l.image_url || '/static/images/dest-tokyo.jpg';
      $('lstFeatured').checked = !!l.is_featured;
      $('lstError').classList.add('hidden');
      openModal('listingModal');
    };

    $('listingForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const id = $('lstId').value;
      const errBox = $('lstError');
      errBox.classList.add('hidden');
      const payload = {
        category: $('lstCategory').value,
        provider: $('lstProvider').value.trim(),
        title: $('lstTitle').value.trim(),
        origin: $('lstOrigin').value.trim(),
        destination: $('lstDestination').value.trim(),
        country: $('lstCountry').value.trim(),
        price: Number($('lstPrice').value),
        available_units: Number($('lstAvail').value),
        total_units: Number($('lstTotal').value),
        description: $('lstDescription').value.trim(),
        highlights: $('lstHighlights').value.trim(),
        image_url: $('lstImage').value,
        is_featured: $('lstFeatured').checked,
      };
      try {
        await apiFetch(id ? `/api/listings/${id}` : '/api/listings', {
          method: id ? 'PUT' : 'POST',
          body: JSON.stringify(payload),
        });
        closeModal('listingModal');
        showToast(id ? 'Listing updated!' : 'New listing created!', 'success');
        loadListings();
        loadStats();
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove('hidden');
      }
    });

    $('advisoryForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        const res = await apiFetch('/api/admin/advisory', {
          method: 'POST',
          body: JSON.stringify({
            subject: $('advSubject').value.trim(),
            message: $('advMessage').value.trim(),
          }),
        });
        showToast(res.message, 'success');
        $('advisoryForm').reset();
        loadStats();
      } catch (err) {
        showToast(err.message, 'error');
      }
    });

    document.querySelectorAll('#adminTabs .pill-tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        document.querySelectorAll('#adminTabs .pill-tab').forEach((t) => t.classList.remove('active'));
        tab.classList.add('active');
        ['bookingsPanel', 'listingsPanel', 'cloudPanel'].forEach((pid) => {
          $(pid).classList.toggle('hidden', pid !== tab.dataset.panel);
        });
      });
    });

    loadStats();
    loadBookings();
    loadListings();
  };

  // ---------------- Auth Page ----------------
  window.initAuthPage = function () {
    const loginForm = $('loginForm');
    const regForm = $('registerForm');
    const errBox = $('authError');

    document.querySelectorAll('#authModeTabs .pill-tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        document.querySelectorAll('#authModeTabs .pill-tab').forEach((t) => t.classList.remove('active'));
        tab.classList.add('active');
        const isLogin = tab.dataset.mode === 'login';
        loginForm.classList.toggle('hidden', !isLogin);
        regForm.classList.toggle('hidden', isLogin);
        errBox.classList.add('hidden');
      });
    });

    $('fillTravelerBtn')?.addEventListener('click', () => {
      document.querySelector('[data-mode="login"]').click();
      $('loginEmail').value = 'alex@travelgo.demo';
      $('loginPassword').value = 'Travel123!';
    });
    $('fillAdminBtn')?.addEventListener('click', () => {
      document.querySelector('[data-mode="login"]').click();
      $('loginEmail').value = 'admin@travelgo.demo';
      $('loginPassword').value = 'Admin123!';
    });

    loginForm?.addEventListener('submit', async (e) => {
      e.preventDefault();
      errBox.classList.add('hidden');
      try {
        const res = await apiFetch('/api/auth/login', {
          method: 'POST',
          body: JSON.stringify({
            email: $('loginEmail').value.trim(),
            password: $('loginPassword').value,
          }),
        });
        showToast(res.message, 'success');
        const nextUrl = loginForm.dataset.next || (res.user.role === 'admin' ? '/admin' : '/');
        setTimeout(() => { window.location.href = nextUrl; }, 500);
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove('hidden');
      }
    });

    regForm?.addEventListener('submit', async (e) => {
      e.preventDefault();
      errBox.classList.add('hidden');
      try {
        const res = await apiFetch('/api/auth/register', {
          method: 'POST',
          body: JSON.stringify({
            full_name: $('regName').value.trim(),
            email: $('regEmail').value.trim(),
            phone: $('regPhone').value.trim(),
            password: $('regPassword').value,
          }),
        });
        showToast(res.message, 'success');
        setTimeout(() => { window.location.href = regForm.dataset.next || '/'; }, 600);
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove('hidden');
      }
    });
  };

  document.addEventListener('DOMContentLoaded', initGlobalUI);
})();
