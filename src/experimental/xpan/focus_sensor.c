/* Opt-in --focus-bracket: how near the viewfinder's eye sensor reacts (see focus_bracket.h, "Eye sensor"). Worker only.
 *
 * The sensor compares its reading with two limits in its own registers: near switches to the viewfinder, far back to the screen. Canon reads them
 * from the camera's factory adjustment each time the sensor starts, into a table in RAM, and writes them to the sensor. This writes higher ones
 * to the registers and to that table, never to the adjustment. The table tells when Canon has started the sensor again. */
#include "focus_bracket.h"
#ifdef OBSERVER_FIRMWARE
#define CODE __attribute__((section(".resident_text")))
#define DATA __attribute__((section(".resident_rodata")))
#else
#define CODE
#define DATA
#endif
#define GET(field) __atomic_load_n(&focus_bracket_state.field, __ATOMIC_ACQUIRE)
#define PUT(field, value) __atomic_store_n(&focus_bracket_state.field, value, __ATOMIC_RELEASE)
#define WORD(address) (*(const volatile uint32_t *)(uintptr_t)(address))
#define RUNNING 0x4a34u  /* 1: the sensor works */
#define TABLE 0x4a54u    /* register, value: near low, near high, far low, far high */
#define SENSOR 0x38u     /* on the I2C bus */
#define REG_READING 0x44u
#define REG_NEAR 0x4bu
#define REG_FAR 0x4du
#define BUS_USER 0x86u
#define SETTLE 25u       /* ticks of 20 ms: Canon's own start is over */
#define READ_TICKS 16u

struct transfer { uint32_t one[3]; uint8_t device, reg; uint16_t write, read; uint32_t data, zero; };

static const uint8_t quarters[FB_SENSOR_LEVELS] DATA = {4u, 5u, 6u, 8u, 12u, 16u, 24u, 32u};
static const char names[FB_SENSOR_LEVELS][8] DATA = {"Canon", "1.25 x", "1.5 x", "2 x", "3 x", "4 x", "6 x", "8 x"};
static uint32_t last, settled, canon, ours;

CODE const char *focus_sensor_name(void)
{
    return names[FB_SENSOR_FIELD(GET(extras))];
}

/* Two registers, low byte first, one at a time as Canon does it. 1: done. */
CODE static uint32_t bus(uint32_t reg, uint32_t *value, uint32_t write)
{
    uint8_t bytes[2] = {(uint8_t)*value, (uint8_t)(*value >> 8)};
    uint32_t good = 0u;
    ((void (*)(uint32_t))FB_BUS_LOCK)(BUS_USER);
    uint32_t channel = ((uint32_t (*)(uint32_t, uint32_t))FB_BUS_OPEN)(1u, 500u);
    if (channel != 1u) { /* 1: no channel within 500 ms, else its handle */
        for (uint32_t i = 0u; i < 2u; ++i) {
            struct transfer t = {{1u, 1u, 1u}, SENSOR, (uint8_t)(reg + i), (uint16_t)write, (uint16_t)!write, (uint32_t)(uintptr_t)&bytes[i], 0u};
            good += ((uint32_t (*)(struct transfer *, uint32_t))(write ? FB_BUS_WRITE : FB_BUS_READ))(&t, channel) == 0u;
        }
        ((void (*)(uint32_t))FB_BUS_CLOSE)(channel);
    }
    ((void (*)(uint32_t))FB_BUS_UNLOCK)(BUS_USER);
    *value = bytes[0] | (uint32_t)((const volatile uint8_t *)bytes)[1] << 8;
    return good == 2u;
}

CODE static uint32_t raise(uint32_t limit, uint32_t level)
{
    limit = limit * quarters[level] >> 2;
    return limit < 0xffffu ? limit : 0xffffu;
}

CODE void focus_sensor_step(void)
{
    volatile uint8_t *table = (volatile uint8_t *)(uintptr_t)TABLE;
    uint32_t now = table[1] | (uint32_t)table[3] << 8 | (uint32_t)table[5] << 16 | (uint32_t)table[7] << 24;
    if (WORD(RUNNING) != 1u || now != last) {
        last = now;
        settled = 0u;
        PUT(sensor, 0u);
        return;
    }
    if (settled < SETTLE) {
        ++settled;
        return;
    }
    if (now != ours)
        canon = now; /* Canon has started the sensor (again) */
    uint32_t near = canon & 0xffffu, far = canon >> 16, level = FB_SENSOR_FIELD(GET(extras));
    if (!far || near <= far) /* not what this was made for */
        return;
    near = raise(near, level);
    far = raise(far, level);
    uint32_t want = near | far << 16;
    if (far < near && want != now) {
        uint32_t up = near > (now & 0xffffu); /* near stays above far in between */
        uint32_t good = up ? bus(REG_NEAR, &near, 1u) && bus(REG_FAR, &far, 1u) : bus(REG_FAR, &far, 1u) && bus(REG_NEAR, &near, 1u);
        if (!good) {
            settled = 0u; /* again in half a second */
            return;
        }
        for (uint32_t i = 0u; i < 4u; ++i)
            table[2u * i + 1u] = (uint8_t)(want >> 8u * i);
        last = ours = now = want;
    }
#if FB_LOG
    if (focus_menu_open() && !(GET(ticks) & (READ_TICKS - 1u))) {
        uint32_t reading = 0u;
        if (bus(REG_READING, &reading, 0u))
            PUT(sensor, reading | now << 16);
    }
#endif
}
