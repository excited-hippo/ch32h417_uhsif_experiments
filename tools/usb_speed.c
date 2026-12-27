// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Excited hippo
/*
 * usb_speed.c - bulk throughput test for a USB device, made for WCH's USB3 example
 * ch32h417/EVT/EXAM/USBSS/DEVICE/CH372Device (endpoint 3 sends and receives without end).
 *
 * Keeps several large bulk transfers queued on each endpoint, so the bus never waits for
 * the program, and prints the average MB/s (1 MB = 10^6 bytes) at the end. The data is not checked.
 *
 * Build:  cc -O2 -o usb_speed tools/usb_speed.c $(pkg-config --cflags --libs libusb-1.0)
 * Run:    ./usb_speed --in            device -> PC on 0x83
 *         ./usb_speed --out           PC -> device on 0x03
 *         ./usb_speed --in --out      both at once
 * Options: -d VID:PID (1a86:5537), -n transfers queued per endpoint (8, or 4 each for --in --out),
 *          -s bytes per transfer (1048576), -t seconds (10, 0 = until Ctrl-C),
 *          --ep-in 0x83, --ep-out 0x03, -i interface (0)
 *
 * Without root, allow the device with a udev rule, e.g. /etc/udev/rules.d/70-ch32h417.rules:
 *   SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="5537", MODE="0666"
 *
 * Linux limits all queued transfers together to 16 MB (usbfs_memory_mb). For more, e.g. WCH's test with
 * -s 4194304 -n 8:  echo 0 | sudo tee /sys/module/usbcore/parameters/usbfs_memory_mb   (0 = no limit)
 */
#include <libusb.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

struct dir {
    const char *name;
    unsigned char ep;
    int on;
    int pending;              /* transfers still submitted */
    unsigned long long bytes; /* transferred in total */
    int errors;
};

static volatile sig_atomic_t stop;
static struct dir dir_in = { .name = "IN ", .ep = 0x83 }, dir_out = { .name = "OUT", .ep = 0x03 };

static void on_signal( int sig )
{
    (void)sig;
    stop = 1;
}

static double now( void )
{
    struct timespec t;
    clock_gettime( CLOCK_MONOTONIC, &t );
    return t.tv_sec + t.tv_nsec * 1e-9;
}

/* a transfer finished: count it and send it straight back, unless stopping */
static void LIBUSB_CALL on_done( struct libusb_transfer *xfer )
{
    struct dir *d = xfer->user_data;

    if( xfer->status == LIBUSB_TRANSFER_COMPLETED ) {
        d->bytes += xfer->actual_length;
    } else if( xfer->status != LIBUSB_TRANSFER_CANCELLED ) {
        d->errors++;
        fprintf( stderr, "%s transfer: %s\n", d->name, libusb_error_name( xfer->status ) );
        if( xfer->status == LIBUSB_TRANSFER_NO_DEVICE )
            stop = 1;
    }

    if( stop || xfer->status == LIBUSB_TRANSFER_CANCELLED || libusb_submit_transfer( xfer ) != 0 )
        d->pending--;
}

static int start_dir( libusb_device_handle *h, struct dir *d, int requests_count, int size,
                      struct libusb_transfer **xfers )
{
    for( int i = 0; i < requests_count; i++ ) {
        unsigned char *buf = malloc( size );
        struct libusb_transfer *x = libusb_alloc_transfer( 0 );
        if( !buf || !x )
            return -1;
        memset( buf, 0xA5, size ); /* same pattern as WCH's test */
        libusb_fill_bulk_transfer( x, h, d->ep, buf, size, on_done, d, 5000 );
        x->flags = LIBUSB_TRANSFER_FREE_BUFFER;
        int r = libusb_submit_transfer( x );
        if( r != 0 ) {
            fprintf( stderr, "submit on 0x%02x: %s\n", d->ep, libusb_error_name( r ) );
            if( r == LIBUSB_ERROR_NO_MEM )
                fprintf( stderr, "  over the 16 MB usbfs limit: lower -n / -s, or raise it (see the top of usb_speed.c)\n" );
            libusb_free_transfer( x );
            return -1;
        }
        xfers[ i ] = x;
        d->pending++;
    }
    return 0;
}

static void usage( void )
{
    fprintf( stderr, "usage: usb_speed [--in] [--out] [-d VID:PID] [-n transfers] [-s bytes] "
                     "[-t seconds] [--ep-in 0x83] [--ep-out 0x03] [-i interface]\n" );
    exit( 2 );
}

int main( int argc, char **argv )
{
    unsigned vid = 0x1a86, pid = 0x5537;
    int requests_count = 0, size = 1 << 20, seconds = 10, iface = 0;

    for( int i = 1; i < argc; i++ ) {
        const char *a = argv[ i ], *v = i + 1 < argc ? argv[ i + 1 ] : NULL;
        if( !strcmp( a, "--in" ) )
            dir_in.on = 1;
        else if( !strcmp( a, "--out" ) )
            dir_out.on = 1;
        else if( v && !strcmp( a, "-d" ) && sscanf( v, "%x:%x", &vid, &pid ) == 2 )
            i++;
        else if( v && !strcmp( a, "-n" ) )
            requests_count = atoi( argv[ ++i ] );
        else if( v && !strcmp( a, "-s" ) )
            size = atoi( argv[ ++i ] );
        else if( v && !strcmp( a, "-t" ) )
            seconds = atoi( argv[ ++i ] );
        else if( v && !strcmp( a, "-i" ) )
            iface = atoi( argv[ ++i ] );
        else if( v && !strcmp( a, "--ep-in" ) )
            dir_in.ep = strtoul( argv[ ++i ], NULL, 0 );
        else if( v && !strcmp( a, "--ep-out" ) )
            dir_out.ep = strtoul( argv[ ++i ], NULL, 0 );
        else
            usage();
    }
    if( !dir_in.on && !dir_out.on )
        dir_in.on = 1;
    if( requests_count == 0 ) /* default: 8 MB queued in all, under the 16 MB usbfs limit */
        requests_count = dir_in.on && dir_out.on ? 4 : 8;
    if( requests_count < 1 || size < 1 )
        usage();

    libusb_context *ctx;
    int r = libusb_init( &ctx );
    if( r != 0 ) {
        fprintf( stderr, "libusb_init: %s\n", libusb_error_name( r ) );
        return 1;
    }
    libusb_device_handle *h = libusb_open_device_with_vid_pid( ctx, vid, pid );
    if( !h ) {
        fprintf( stderr, "device %04x:%04x not found (or no permission)\n", vid, pid );
        return 1;
    }
    static const char *speeds[] = { "unknown", "low", "full", "high (USB 2)", "super (USB 3)",
                                    "super+ (USB 3)" };
    int sp = libusb_get_device_speed( libusb_get_device( h ) );
    printf( "device %04x:%04x, speed %s\n", vid, pid,
            sp >= 0 && sp < 6 ? speeds[ sp ] : speeds[ 0 ] );

    libusb_set_auto_detach_kernel_driver( h, 1 );
    r = libusb_claim_interface( h, iface );
    if( r != 0 ) {
        fprintf( stderr, "claim interface %d: %s\n", iface, libusb_error_name( r ) );
        return 1;
    }

    signal( SIGINT, on_signal );
    struct libusb_transfer **xin = calloc( requests_count, sizeof *xin );
    struct libusb_transfer **xout = calloc( requests_count, sizeof *xout );
    int failed = ( dir_in.on && start_dir( h, &dir_in, requests_count, size, xin ) ) ||
                 ( dir_out.on && start_dir( h, &dir_out, requests_count, size, xout ) );
    if( failed )
        stop = 1;
    else
        printf( "%d x %d bytes queued per endpoint\n", requests_count, size );
    fflush( stdout );
    /* libusb runs the callbacks (count + resubmit) only inside handle_events */
    double t0 = now();
    while( !stop ) {
        struct timeval tv = { 0, 100000 };
        libusb_handle_events_timeout_completed( ctx, &tv, NULL );
        if( seconds > 0 && now() - t0 >= seconds )
            stop = 1;
    }

    /* cancel what is still queued and wait for the callbacks */
    double t_end = now();
    for( int i = 0; i < requests_count; i++ ) {
        if( xin[ i ] )
            libusb_cancel_transfer( xin[ i ] );
        if( xout[ i ] )
            libusb_cancel_transfer( xout[ i ] );
    }
    while( dir_in.pending > 0 || dir_out.pending > 0 ) {
        struct timeval tv = { 0, 100000 };
        libusb_handle_events_timeout_completed( ctx, &tv, NULL );
    }

    struct dir *ds[] = { &dir_in, &dir_out };
    for( int k = 0; k < 2; k++ ) {
        struct dir *d = ds[ k ];
        if( !d->on || failed )
            continue;
        printf( "%s 0x%02x: %.1f MB in %.1f s = %.1f MB/s average, %d errors\n", d->name, d->ep,
                d->bytes / 1e6, t_end - t0, d->bytes / ( t_end - t0 ) / 1e6, d->errors );
    }

    for( int i = 0; i < requests_count; i++ ) {
        if( xin[ i ] )
            libusb_free_transfer( xin[ i ] );
        if( xout[ i ] )
            libusb_free_transfer( xout[ i ] );
    }
    libusb_release_interface( h, iface );
    libusb_close( h );
    libusb_exit( ctx );
    return failed;
}
