// Burn vault. The live build derives USD value from accounts in pricing.h.
// -DTEST_ONLY is an incompatible local/devnet fixture accepting signed test data.
#include <sol/deserialize.h>
#include <sol/cpi.h>

#define MINT_UNITS 1000000000000000UL  // 1 billion / 6 decimals
#define BPS_UNITS (MINT_UNITS / 10000UL)
#define COUNT 20
#define MAGIC 71
#ifdef TEST_ONLY
#define VERSION 2
#else
#define VERSION 1
#endif
#define CHECK(expr, code) do { if (!(expr)) return (code); } while (0)

static const SolPubkey TOKEN = {{6,221,246,225,215,101,161,147,217,203,225,70,
  206,235,121,172,28,180,133,237,95,91,55,145,58,140,245,133,126,255,0,169}};
static const SolPubkey TOKEN_2022 = {{6,221,246,225,238,117,143,222,24,66,93,188,
  228,108,205,218,182,26,252,77,131,185,13,39,254,189,249,40,216,161,139,252}};
static const SolPubkey CLOCK = {{6,167,213,23,24,199,116,201,40,86,99,152,105,
  29,94,182,139,94,184,163,155,75,109,92,115,85,91,33,0,0,0,0}};

typedef struct { uint64_t usd, bps; } Step;
static const Step plan[COUNT] = {
    {30000,100},{50000,150},{75000,150},{100000,200},{150000,200},
    {250000,200},{500000,200},{750000,250},{1000000,250},{2000000,300},
    {5000000,300},{10000000,300},{25000000,300},{50000000,300},{100000000,300},
    {250000000,300},{500000000,300},{1000000000,300},{5000000000UL,300},{10000000000UL,300}
};

typedef struct {
    uint8_t magic, bump, paid, pending, highest, active, venue, version;
    uint64_t last_observation;
    SolPubkey reporter, mint, vault;
    uint64_t last_execution;
} State;
_Static_assert(sizeof(State)==120, "state layout");

static inline uint64_t read64(const uint8_t *p) {
    uint64_t n=0;
    for (int i=0;i<8;i++) n |= (uint64_t)p[i] << (8*i);
    return n;
}
static inline bool empty_opt(const uint8_t *p) {
    return (p[0]|p[1]|p[2]|p[3])==0;
}
static inline bool key_eq(const SolPubkey *a, const SolPubkey *b) {
    return SolPubkey_same(a,b);
}
static inline void copy_key(SolPubkey *out, const SolPubkey *in) {
    for (int i=0;i<32;i++) out->x[i]=in->x[i];
}

// Only plain SPL layouts or a narrow subset of Token-2022 extensions.
// Reject any other TLV, including permanent delegates, fees and transfer hooks.
static inline bool supported_layout(const SolAccountInfo *a, bool mint, bool v2) {
    const uint64_t n=a->data_len;
    const uint8_t *d=a->data;
    if(n==(mint ? 82 : 165)) return true;
    if(!v2 || n<170 || n==355 || d[165]!=(mint ? 1 : 2)) return false;
    if(!mint) return n==170 && d[166]==7 && d[167]==0 && d[168]==0 && d[169]==0;
    // Mint TLVs start after 82 base bytes, 83 padding bytes and a type byte.
    uint64_t pos=166;
    bool pointer=false, metadata=false;
    for(int i=0;i<2 && pos<n;i++) {
        if(n-pos<4) return false;
        uint64_t kind=d[pos]+256u*d[pos+1], size=d[pos+2]+256u*d[pos+3];
        pos+=4;
        if(size>n-pos) return false;
        if(kind==18 && !pointer && size==64) pointer=true; // MetadataPointer
        else if(kind==19 && !metadata && size>=80) metadata=true; // TokenMetadata
        else return false;
        // Both supported extensions refer to this same mint at offset 32.
        if(!key_eq((const SolPubkey *)(d+pos+32),a->key)) return false;
        pos+=size;
    }
    return pointer && pos==n;
}

#ifndef TEST_ONLY
#include "pricing.h"
#endif

// [state, keeper, mint, vault, PDA authority, SPL token program, Clock].
// Live observation also requires [curve, pool, base vault, quote vault, Pyth].
uint64_t entrypoint(const uint8_t *input) {
    SolAccountInfo a[12];
    SolParameters p={.ka=a};
    CHECK(sol_deserialize(input,&p,12) && p.data_len>=1,1);
    const uint8_t op=p.data[0];
#ifdef TEST_ONLY
    CHECK(p.ka_num==7,1);
#else
    CHECK(p.ka_num==(op==1 ? 12 : 7),1);
#endif
    CHECK(a[0].is_writable && a[0].data_len==sizeof(State) && key_eq(a[0].owner,p.program_id),2);
    // Anyone can settle an already confirmed debt. Binding to the original
    // keeper account remains mandatory, even when its signature is omitted.
    CHECK(op==2 || a[1].is_signer,3);
    const bool v2=key_eq(a[5].key,&TOKEN_2022);
    CHECK((key_eq(a[5].key,&TOKEN) || v2) && a[5].executable,4);
    CHECK(key_eq(a[6].key,&CLOCK) && a[6].data_len>=8,5);
    CHECK(key_eq(a[2].owner,a[5].key) && supported_layout(&a[2],true,v2) && a[2].is_writable,6);
    CHECK(key_eq(a[3].owner,a[5].key) && supported_layout(&a[3],false,v2) && a[3].is_writable,7);

    const uint8_t *m=a[2].data,*v=a[3].data;
    // Frozen supply and no freeze authority. Initialized, non-native vault with
    // no delegate, third-party close authority, or different SPL mint.
    CHECK(empty_opt(m) && m[44]==6 && m[45]==1 && empty_opt(m+46),8);
    CHECK(key_eq((const SolPubkey *)v,a[2].key) && key_eq((const SolPubkey *)(v+32),a[4].key),9);
    CHECK(empty_opt(v+72) && v[108]==1 && empty_opt(v+109) && empty_opt(v+129),10);

    State *s=(State *)a[0].data;
    uint8_t bump=0;
    const SolSignerSeed seeds[]={{(const uint8_t *)"burn",4},{a[0].key->x,32},{&bump,1}};
    SolPubkey pda;
    CHECK(sol_try_find_program_address(seeds,2,p.program_id,&pda,&bump)==0 && key_eq(&pda,a[4].key),11);

    const uint64_t balance=read64(v+64), supply=read64(m+36);
    CHECK(supply<=MINT_UNITS && balance<=supply,13);
    if (op==0) {
        CHECK(p.data_len==1 && a[0].is_signer && s->magic==0,12);
        s->magic=MAGIC;
        s->bump=bump;
        s->pending=s->paid=s->highest=s->venue=0;
        s->active=balance>=MINT_UNITS/2;
        s->version=VERSION;
        s->last_observation=s->last_execution=0;
        copy_key(&s->reporter,a[1].key);
        copy_key(&s->mint,a[2].key);
        copy_key(&s->vault,a[3].key);
        return SUCCESS;
    }
    CHECK(op==1 || (op==2 && p.data_len==1),14);
    CHECK(s->magic==MAGIC && s->version==VERSION && s->highest<=COUNT && s->paid<=s->highest &&
        s->pending<=COUNT && bump==s->bump && s->venue<=2 && s->active<=1 && (s->active || !s->paid),15);
    CHECK(key_eq(a[1].key,&s->reporter) && key_eq(a[2].key,&s->mint) && key_eq(a[3].key,&s->vault),16);

    if(op==1) {
        const uint64_t now=read64(a[6].data);
#ifdef TEST_ONLY
        CHECK(p.data_len==17 || p.data_len==18,14);
        const uint64_t observed=read64(p.data+1), usd=read64(p.data+9);
        const uint8_t venue=p.data_len==18?p.data[17]:1;
#else
        CHECK(p.data_len==1,14);
        const uint64_t observed=now;
        uint64_t usd=0;
        uint8_t venue=0;
        const uint64_t price_error=live_cap(a,&usd,&venue);
        if(price_error) return price_error;
#endif
        CHECK((venue==1 || venue==2) && venue>=s->venue,20);
        CHECK(observed<=now && now-observed<=32 && observed>s->last_observation,17);
        if(s->last_observation) {
            CHECK(observed-s->last_observation>=16 && now>=s->last_execution && now-s->last_execution>=16,18);
        }
        uint8_t tier=0;
        while(tier<COUNT && plan[tier].usd<=usd) tier++;
        // Never pair a curve sample with a pool sample. The confirmed high
        // persists across migrations, long gaps, price drops and delayed funding.
        if(s->venue==venue && s->last_observation && observed-s->last_observation<=150 &&
           now-s->last_execution<=150) {
            const uint8_t pair=tier<s->pending?tier:s->pending;
            if(pair>s->highest) s->highest=pair;
        }
        s->last_observation=observed;
        s->last_execution=now;
        s->pending=tier;
        s->venue=venue;
    }

    // A partial deposit never vests. Once active, the vault must cover the
    // ENTIRE remaining commitment, independent of unrelated holder burns.
    if(!s->active) {
        if(balance<MINT_UNITS/2) return SUCCESS;
        s->active=1;
    }
    uint64_t paid=0, amount=0;
    for(uint8_t i=0;i<s->highest;i++) {
        if(i<s->paid) paid+=plan[i].bps*BPS_UNITS;
        else amount+=plan[i].bps*BPS_UNITS;
    }
    CHECK(paid+amount<=MINT_UNITS/2 && balance>=MINT_UNITS/2-paid,19);
    if(!amount) return SUCCESS;
    uint8_t data[10];
    data[0]=15; // SPL Token BurnChecked
    for(int i=0;i<8;i++) data[1+i]=(uint8_t)(amount>>(8*i));
    data[9]=6;
    SolAccountMeta metas[]={{a[3].key,true,false},{a[2].key,true,false},{a[4].key,false,true}};
    SolInstruction ix={a[5].key,metas,3,data,10};
    SolSignerSeeds signer={seeds,3};
    const uint64_t rc=sol_invoke_signed(&ix,a,7,&signer,1);
    if (rc) return rc;  // runtime rolls back the whole transaction on failure
    s->paid=s->highest;
    return SUCCESS;
}
