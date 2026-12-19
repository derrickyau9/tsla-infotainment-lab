/* The worker validates the lab's server PID before opening this private display.
 * A frame is borrowed until the next call to capture_jpeg or capture_close. */
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XShm.h>
#ifdef LAB_USE_DAMAGE
#include <X11/extensions/Xdamage.h>
#endif
#include <limits.h>
#include <stdlib.h>
#include <sys/shm.h>
#include <turbojpeg.h>

struct capture {
    Display *display;
    Window root;
    XImage *image;
    XShmSegmentInfo shm;
    int attached;
    tjhandle encoder;
    unsigned char *jpeg;
    unsigned long capacity;
#ifdef LAB_USE_DAMAGE
    Damage damage;
    int damage_event;
#endif
};

int capture_fd(void *handle) {
#ifdef LAB_USE_DAMAGE
    struct capture *c = handle;
    if (c && c->damage) return ConnectionNumber(c->display);
#else
    (void)handle;
#endif
    return -1;
}

int capture_changed(void *handle) {
#ifdef LAB_USE_DAMAGE
    struct capture *c = handle;
    if (!c || !c->damage) return 1;
    /* A synchronous image request may have moved events from the socket
     * into Xlib's queue. Drain both sources before the caller polls the fd. */
    int changed = 0;
    while (XPending(c->display)) {
        XEvent event;
        XNextEvent(c->display, &event);
        if (event.type == c->damage_event &&
            ((XDamageNotifyEvent *)&event)->damage == c->damage)
            changed = 1;
    }
    if (changed) {
        XDamageSubtract(c->display, c->damage, None, None);
        XFlush(c->display);
    }
    return changed;
#else
    (void)handle;
    return 1;
#endif
}

void capture_close(void *handle) {
    struct capture *c = handle;
    if (!c) return;
#ifdef LAB_USE_DAMAGE
    if (c->damage) XDamageDestroy(c->display, c->damage);
#endif
    if (c->attached) {
        XShmDetach(c->display, &c->shm);
        XSync(c->display, False);
    }
    if (c->image) {
        c->image->data = NULL;
        XDestroyImage(c->image);
    }
    if (c->shm.shmaddr != (char *)-1) shmdt(c->shm.shmaddr);
    if (c->shm.shmid >= 0) shmctl(c->shm.shmid, IPC_RMID, NULL);
    if (c->display) XCloseDisplay(c->display);
    if (c->encoder) tjDestroy(c->encoder);
    if (c->jpeg) tjFree(c->jpeg);
    free(c);
}

void *capture_open(const char *display, int width, int height) {
    /* No implicit DISPLAY, desktop (:0), remote host, or alternate screen. */
    if (!display || display[0] != ':' || display[1] < '1' || display[1] > '5' ||
        display[2] < '0' || display[2] > '9' || display[3] ||
        (display[1] == '1' && display[2] != '9') ||
        width < 1 || height < 1 || width > 4096 || height > 4096)
        return NULL;

    struct capture *c = calloc(1, sizeof(*c));
    if (!c) return NULL;
    c->shm.shmid = -1;
    c->shm.shmaddr = (char *)-1;
    Display *d = c->display = XOpenDisplay(display);
    if (!d || DisplayWidth(d, 0) != width || DisplayHeight(d, 0) != height ||
        !XShmQueryExtension(d))
        goto fail;
    c->root = RootWindow(d, 0);
    XImage *im = c->image = XShmCreateImage(d, DefaultVisual(d, 0),
        DefaultDepth(d, 0), ZPixmap, NULL, &c->shm, width, height);
    if (!im || im->bits_per_pixel != 32 || im->byte_order != LSBFirst ||
        im->red_mask != 0xff0000 || im->green_mask != 0xff00 || im->blue_mask != 0xff ||
        im->bytes_per_line != width * 4)
        goto fail;

    c->shm.shmid = shmget(IPC_PRIVATE, (size_t)im->bytes_per_line * height,
                          IPC_CREAT | 0600);
    if (c->shm.shmid < 0) goto fail;
    c->shm.shmaddr = shmat(c->shm.shmid, NULL, 0);
    if (c->shm.shmaddr == (char *)-1) goto fail;
    im->data = c->shm.shmaddr;
    /* Linux permits the server to attach after IPC_RMID. Even a killed
     * worker therefore leaves no persistent shared memory behind. */
    if (shmctl(c->shm.shmid, IPC_RMID, NULL) != 0) goto fail;
    c->shm.readOnly = False;
    c->attached = XShmAttach(d, &c->shm);
    c->shm.shmid = -1;
    if (!c->attached) goto fail;

    c->encoder = tjInitCompress();
    c->capacity = tjBufSize(width, height, TJSAMP_420);
    if (!c->encoder || !c->capacity || c->capacity > INT_MAX) goto fail;
    c->jpeg = tjAlloc((int)c->capacity);
    if (!c->jpeg) goto fail;
#ifdef LAB_USE_DAMAGE
    int event_base, error_base, major, minor;
    if (XDamageQueryExtension(d, &event_base, &error_base) &&
        XDamageQueryVersion(d, &major, &minor)) {
        c->damage_event = event_base + XDamageNotify;
        c->damage = XDamageCreate(d, c->root, XDamageReportNonEmpty);
        XFlush(d);
    }
#endif
    return c;

fail:
    capture_close(c);
    return NULL;
}

int capture_jpeg(void *handle, int quality, const unsigned char **out) {
    struct capture *c = handle;
    if (!out) return -1;
    *out = NULL;
    if (!c || quality < 1 || quality > 100) return -1;
    XImage *im = c->image;
    if (!XShmGetImage(c->display, c->root, im, 0, 0, AllPlanes)) return -1;
    unsigned long size = c->capacity;
    if (tjCompress2(c->encoder, (const unsigned char *)im->data, im->width,
                    im->bytes_per_line, im->height, TJPF_BGRX, &c->jpeg,
                    &size, TJSAMP_420, quality, TJFLAG_NOREALLOC | TJFLAG_FASTDCT)
            || !size || size > c->capacity)
        return -1;
    *out = c->jpeg;
    return (int)size;
}
