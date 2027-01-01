#pragma once
// Read-only accounts for a live observation: Pump curve, canonical PumpSwap
// pool, pool's base ATA, pool's WSOL ATA and the Pyth sponsored feed.
// IDLs: pump-fun/pump-public-docs e244b35ba70864c029411e81ed1bbd4dee4d2926.
// Receiver: pyth-network/pyth-crosschain 22d153271b63d1fd78a5d25ed8f29487ec7bc62b.
// No floating point, caller supplied ratios, token symbol or token discovery.
static const SolPubkey LAUNCH = {{1,86,224,246,147,102,90,207,68,219,21,104,191,23,91,170,
 81,137,203,151,245,210,255,59,101,93,43,182,253,109,24,176}};
static const SolPubkey AMM = {{12,20,222,252,130,94,198,118,148,37,8,24,187,101,64,101,
 244,41,141,49,86,213,113,180,212,248,9,12,24,233,168,99}};
static const SolPubkey ATA_ID = {{140,151,37,143,78,36,137,241,187,61,16,41,20,142,13,131,
 11,90,19,153,218,255,16,132,4,142,123,216,219,233,248,89}};
static const SolPubkey WSOL = {{6,155,136,87,254,171,129,132,251,104,127,99,70,24,192,53,
 218,196,57,220,26,235,59,85,152,160,240,0,0,0,0,1}};
static const SolPubkey ZERO_PK = {{0}};
static const SolPubkey PYTH_ACCOUNT = {{96,49,71,4,52,13,237,223,55,31,212,36,114,20,143,36,
 142,157,26,109,26,94,178,172,58,205,139,127,213,214,178,67}};
static const SolPubkey PYTH_RECEIVER = {{12,183,250,187,82,247,166,72,187,91,49,125,154,1,139,144,
 87,203,2,71,116,250,254,1,230,196,223,152,204,56,88,129}};
static const SolPubkey SOL_USD_FEED = {{239,13,139,111,218,44,235,164,29,161,93,64,149,209,218,57,
 42,13,47,142,208,198,199,188,15,76,250,200,194,128,181,109}};

// A product of three u64 factors fits in six little-endian 32-bit limbs.
// Each multiply-add, including carry, is at most 2^64 - 1.
static __attribute__((noinline)) void product3(uint32_t *r, uint64_t a, uint64_t b, uint64_t c) {
    uint32_t ab[4]={0};
    for(int i=0;i<2;i++) {
        uint64_t carry=0;
        for(int j=0;j<2;j++) {
            uint64_t v=(uint64_t)(uint32_t)(a>>(32*i))*(uint32_t)(b>>(32*j))+ab[i+j]+carry;
            ab[i+j]=(uint32_t)v;
            carry=v>>32;
        }
        ab[i+2]=(uint32_t)carry;
    }
    for(int i=0;i<6;i++) r[i]=0;
    for(int i=0;i<2;i++) {
        uint64_t carry=0;
        for(int j=0;j<4;j++) {
            uint64_t v=(uint64_t)(uint32_t)(c>>(32*i))*ab[j]+r[i+j]+carry;
            r[i+j]=(uint32_t)v;
            carry=v>>32;
        }
        r[i+4]=(uint32_t)carry;
    }
}

// Return the largest satisfied threshold, not the full quote. The caller only
// needs an exact tier comparison. Base and supply both use raw mint units.
static __attribute__((noinline)) uint64_t price_threshold(uint64_t quote, uint64_t supply,
                                                        uint64_t px, uint64_t base) {
    uint32_t l[6],r[6];
    product3(l,quote,supply,px);
    unsigned lo=0, hi=COUNT;
    while(lo<hi) {
        unsigned mid=lo+(hi-lo)/2;
        // 10^9 lamports per SOL and 10^8 price units per USD.
        product3(r,base,plan[mid].usd,100000000000000000UL);
        int j=5;
        while(j>=0 && l[j]==r[j]) j--;
        if(j<0 || l[j]>r[j]) lo=mid+1;
        else hi=mid;
    }
    return lo ? plan[lo-1].usd : 0;
}

static inline bool at_key(const uint8_t *p, const SolPubkey *k) {
    return key_eq((const SolPubkey *)p,k);
}

static __attribute__((noinline)) bool pool_token(const SolAccountInfo *v, const SolPubkey *pool,
                const SolPubkey *mint, const SolPubkey *token, bool native) {
    const uint8_t *d=v->data;
    if(!key_eq(v->owner,token) || !supported_layout(v,false,key_eq(token,&TOKEN_2022)) ||
       !at_key(d,mint) || !at_key(d+32,pool) || d[108]!=1 || !empty_opt(d+72) ||
       !empty_opt(d+129) || d[109]!=native || d[110] || d[111] || d[112]) return false;
    const SolSignerSeed seeds[]={{pool->x,32},{token->x,32},{mint->x,32}};
    SolPubkey ata;
    uint8_t bump;
    return !sol_try_find_program_address(seeds,3,&ATA_ID,&ata,&bump) && key_eq(&ata,v->key);
}

static __attribute__((noinline)) uint64_t swap_reserves(SolAccountInfo *a, uint64_t *base, uint64_t *quote) {
    const uint8_t *p=a[8].data;
    const uint64_t n=a[8].data_len;
    const SolPubkey *mint=a[2].key,*pool=a[8].key;
    // Reject truncated VQR or fee fields, permit legacy and padded layouts.
    CHECK(key_eq(a[8].owner,&AMM) && (n==245 || n==261 || n==271 || n>=287),40);
    CHECK(read64(p)==0xbc6db111046d9af1UL && !p[9] && !p[10] && !p[243],41);
    const SolSignerSeed auth_seeds[]={{(const uint8_t *)"pool-authority",14},{mint->x,32}};
    SolPubkey authority,expected;
    uint8_t bump;
    CHECK(!sol_try_find_program_address(auth_seeds,2,&LAUNCH,&authority,&bump) &&
          at_key(p+11,&authority) && at_key(p+43,mint) && at_key(p+75,&WSOL),42);
    const SolSignerSeed pool_seeds[]={{(const uint8_t *)"pool",4},{ZERO_PK.x,2},
                                     {authority.x,32},{mint->x,32},{WSOL.x,32}};
    CHECK(!sol_try_find_program_address(pool_seeds,5,&AMM,&expected,&bump) &&
          key_eq(pool,&expected) && p[8]==bump,43);
    CHECK(at_key(p+139,a[9].key) && at_key(p+171,a[10].key),44);
    CHECK(pool_token(&a[9],pool,mint,a[5].key,false) && pool_token(&a[10],pool,&WSOL,&TOKEN,true),45);
    *base=read64(a[9].data+64);
    const uint64_t q=read64(a[10].data+64);
    if(n>=287) {
        const uint64_t protocol=read64(p+271),creator=read64(p+279);
        CHECK(protocol<q && creator<q-protocol,46);
    }
    // Fees reduce actual liquidity. They are already in the signed i128
    // virtual quote adjustment and must not be subtracted again from price.
    // Accept precisely the adjustments giving a positive u64 result.
    *quote=q;
    if(n>=261) {
        const uint64_t low=read64(p+245),high=read64(p+253);
        *quote=q+low;
        CHECK((!high && *quote>=q) || (high==~(uint64_t)0 && *quote<q),47);
    }
    CHECK(q,48);
    return 0;
}

static __attribute__((noinline)) uint64_t live_cap(SolAccountInfo *a, uint64_t *usd, uint8_t *venue) {
    // Static sol_get_stack_height syscall. Also keep all price accounts
    // read-only transaction-wide to exclude atomic swaps in this transaction.
    CHECK(((uint64_t(*)(void))2236820884UL)()==1,30);
    for(int i=7;i<12;i++) CHECK(!a[i].is_writable,31);
    const uint8_t *o=a[11].data;
    CHECK(key_eq(a[11].key,&PYTH_ACCOUNT) && key_eq(a[11].owner,&PYTH_RECEIVER) &&
          a[11].data_len==134 && read64(o)==0xcdf47e9d6323f122UL,32);
    CHECK(o[40]==1 && at_key(o+41,&SOL_USD_FEED) && o[89]==248 && o[90]==255 &&
          o[91]==255 && o[92]==255 && a[6].data_len>=40,33);
    const uint64_t now=read64(a[6].data+32),stamp=read64(o+93),px=read64(o+73);
    CHECK(!(now>>63) && stamp<=now && now-stamp<=90 && px && !(px>>63) && read64(o+81)<=px/100,34);
    const uint8_t *d=a[7].data;
    const SolSignerSeed seeds[]={{(const uint8_t *)"bonding-curve",13},{a[2].key->x,32}};
    SolPubkey curve;
    uint8_t bump;
    CHECK(!sol_try_find_program_address(seeds,2,&LAUNCH,&curve,&bump) &&
          key_eq(&curve,a[7].key) && key_eq(a[7].owner,&LAUNCH) && a[7].data_len>=115,35);
    CHECK(read64(d)==0x60acd86037f8b717UL && read64(d+40)==MINT_UNITS && d[48]<=1 &&
          !d[81] && (at_key(d+83,&ZERO_PK) || at_key(d+83,&WSOL)),36);
    uint64_t base=read64(d+8),quote=read64(d+16);
    if(d[48]) {
        CHECK(!base && !quote && !read64(d+24) && !read64(d+32),37);
        uint64_t rc=swap_reserves(a,&base,&quote);
        if(rc) return rc;
        *venue=2;
    } else *venue=1;
    const uint64_t supply=read64(a[2].data+36);
    CHECK(base && quote && supply && supply<=MINT_UNITS,38);
    *usd=price_threshold(quote,supply,px,base);
    return SUCCESS;
}
