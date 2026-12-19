#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdbool.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include <X11/Xlib.h>
static void *desktop_touch;
static _Thread_local int native_mouse_dispatch;
static Window owned_windows[256];
static void remember_window(Window w) {
    for (int i=0;i<256;i++) if (!owned_windows[i]) { owned_windows[i]=w; return; }
}
static bool owns_window(Window w) {
    for (int i=0;i<256;i++) if (owned_windows[i]==w) return true;
    return false;
}
Window XCreateWindow(Display *d,Window parent,int x,int y,unsigned width,unsigned height,
                     unsigned border,int depth,unsigned cls,Visual *visual,unsigned long mask,XSetWindowAttributes *a) {
    static Window (*next)(Display*,Window,int,int,unsigned,unsigned,unsigned,int,unsigned,Visual*,unsigned long,XSetWindowAttributes*);
    if (!next) next=dlsym(RTLD_NEXT,"XCreateWindow");
    Window w=next(d,parent,x,y,width,height,border,depth,cls,visual,mask,a);
    remember_window(w); return w;
}
Window XCreateSimpleWindow(Display *d,Window parent,int x,int y,unsigned width,unsigned height,
                           unsigned border,unsigned long border_pixel,unsigned long background) {
    static Window (*next)(Display*,Window,int,int,unsigned,unsigned,unsigned,unsigned long,unsigned long);
    if (!next) next=dlsym(RTLD_NEXT,"XCreateSimpleWindow");
    Window w=next(d,parent,x,y,width,height,border,border_pixel,background);
    remember_window(w); return w;
}
int XDestroyWindow(Display *d,Window w) {
    static int (*next)(Display*,Window);
    if (!next) next=dlsym(RTLD_NEXT,"XDestroyWindow");
    for (int i=0;i<256;i++) if (owned_windows[i]==w) owned_windows[i]=0;
    return next(d,w);
}
/* Firmware selects paint events for its display but normally reads touch from
 * vehicle hardware. Enable standard X11 input on its desktop display window. */
int XSelectInput(Display *d, Window w, long mask) {
    static int (*next)(Display*,Window,long);
    static Window (*root)(Display*);
    static int (*geometry)(Display*,Window,Window*,int*,int*,unsigned*,unsigned*,unsigned*,unsigned*);
    if (!next) {
        next=dlsym(RTLD_NEXT,"XSelectInput");
        root=dlsym(RTLD_NEXT,"XDefaultRootWindow");
        geometry=dlsym(RTLD_NEXT,"XGetGeometry");
    }
    if ((mask & (1L<<15)) && w != root(d) && owns_window(w)) {
        Window r; int x,y; unsigned width,height,border,depth;
        if (geometry(d,w,&r,&x,&y,&width,&height,&border,&depth) && width>200 && height>200) {
            mask |= (1L<<0)|(1L<<1)|(1L<<2)|(1L<<3)|(1L<<6);
            fprintf(stderr,"Native X11 input enabled on window 0x%lx (%ux%u)\n",w,width,height);
        }
    }
    return next(d,w,mask);
}
void touch_ctor(void *self, void *display) __asm__("_ZN11TouchDeviceC1EP13DisplayDevice");
void touch_ctor(void *self, void *display) {
    static void (*next)(void*,void*);
    if (!next) next=dlsym(RTLD_NEXT,"_ZN11TouchDeviceC1EP13DisplayDevice");
    next(self,display);
    desktop_touch=self;
    fprintf(stderr,"Native mouse-to-touch adapter attached\n");
}
static void forward_mouse(void *event) {
    static void (*mouse)(void*,void*);
    if (!mouse) mouse=dlsym(RTLD_NEXT,"_ZN11TouchDevice10mouseEventEP11QMouseEvent");
    if (desktop_touch && mouse) {
        native_mouse_dispatch=1;
        mouse(desktop_touch,event);
        native_mouse_dispatch=0;
    }
}
void queue_event(void *self,int id,bool down,int x,int y,long long timestamp)
    __asm__("_ZN11TouchDriver10queueEventEibiix");
void queue_event(void *self,int id,bool down,int x,int y,long long timestamp) {
    static void (*next)(void*,int,bool,int,int,long long);
    static double *scale;
    if (!next) {
        next=dlsym(RTLD_NEXT,"_ZN11TouchDriver10queueEventEibiix");
        scale=dlsym(RTLD_DEFAULT,"_ZN13DisplayDevice11windowScaleE");
    }
    if (native_mouse_dispatch && scale && *scale > 0.1 && *scale < 4.0) {
        x=(int)(x / *scale + 0.5);
        y=(int)(y / *scale + 0.5);
    }
    next(self,id,down,x,y,timestamp);
}
void press(void *self, void *event) __asm__("_ZN19DisplayDeviceWidget15mousePressEventEP11QMouseEvent");
void press(void *self, void *event) {
    static void (*next)(void*,void*);
    if (!next) next=dlsym(RTLD_NEXT,"_ZN19DisplayDeviceWidget15mousePressEventEP11QMouseEvent");
    next(self,event);
    forward_mouse(event);
}
void release(void *self, void *event) __asm__("_ZN19DisplayDeviceWidget17mouseReleaseEventEP11QMouseEvent");
void release(void *self, void *event) { (void)self; forward_mouse(event); }
void motion(void *self, void *event) __asm__("_ZN19DisplayDeviceWidget14mouseMoveEventEP11QMouseEvent");
void motion(void *self, void *event) { (void)self; forward_mouse(event); }

/* The desktop viewer owns slots 0..9. QtCar reserves 14 and 15 for
 * mouse gestures. Pump the socket only on the display's event thread. */
enum { CONTACTS=10, ALL_CONTACTS=(1<<CONTACTS)-1 };
typedef struct { int mask, xy[2*CONTACTS]; } TouchFrame;
static TouchFrame live;
static unsigned visible;
static void *touch_driver;
static int listener=-1, client=-1, browser_fd=-1;
static void (*browser_frame)(unsigned,bool);
static int inherited_fd(const char *key) {
    const char *value=getenv(key);
    if (!value) return -1;
    char *end;
    long fd=strtol(value,&end,10);
    if (*end || fd<3 || fd>1048575 || fcntl((int)fd,F_SETFD,FD_CLOEXEC)<0) return -1;
    unsetenv(key);
    return (int)fd;
}
void *load_driver(const void *name,bool a,bool b) __asm__("_ZN11TouchDriver4loadERK7QStringbb");
void *load_driver(const void *name,bool a,bool b) {
    void *(*next)(const void*,bool,bool)=dlsym(RTLD_NEXT,"_ZN11TouchDriver4loadERK7QStringbb");
    void *driver=next(name,a,b);
    if (listener<0) listener=inherited_fd("LAB_TOUCH_FD");
    if (listener>=0 && driver) {
        touch_driver=driver;
        if (browser_fd<0) browser_fd=inherited_fd("LAB_BROWSER_TOUCH_FD");
        browser_frame=dlsym(RTLD_DEFAULT,"lab_browser_touch_frame");
        fprintf(stderr,"Lab touchscreen attached (10 slots, web=%d)\n",browser_fd>=0 && browser_frame!=NULL);
    }
    return driver;
}
bool lab_touch_position(int id,int *x,int *y) {
    if (id<0 || id>=CONTACTS || !(visible & (1u<<id))) return false;
    *x=live.xy[id*2]; *y=live.xy[id*2+1];
    return true;
}
void lab_send_browser_touch(int mode,int mask,const int *xy) {
    if (browser_fd<0) return;
    int packet[2+CONTACTS*2]={mode,mask};
    memcpy(packet+2,xy,sizeof(live.xy));
    if (send(browser_fd,packet,sizeof(packet),MSG_DONTWAIT|MSG_NOSIGNAL)<0) {
        /* Never block QtCar behind a stalled renderer. EOF cancels all web
         * contacts if a frame can no longer be delivered in order. */
        close(browser_fd);
        browser_fd=-1;
    }
}
static bool read_frame(TouchFrame *frame) {
    if (client<0) {
        client=accept4(listener,NULL,NULL,SOCK_CLOEXEC|SOCK_NONBLOCK);
        if (client<0) return false;
        struct ucred peer;
        socklen_t len=sizeof(peer);
        if (getsockopt(client,SOL_SOCKET,SO_PEERCRED,&peer,&len) || peer.uid!=getuid()) {
            close(client); client=-1; return false;
        }
    }
    ssize_t n=recv(client,frame,sizeof(*frame),MSG_TRUNC|MSG_DONTWAIT);
    if (n<0 && (errno==EINTR || errno==EAGAIN)) return false;
    if (n==sizeof(*frame) && frame->mask>=-1 && frame->mask<=ALL_CONTACTS) {
        bool valid=true;
        for (int i=0;i<CONTACTS*2;i++) if ((unsigned)frame->xy[i]>=16384) valid=false;
        if (valid) return true;
    }
    close(client); client=-1;
    frame->mask=-1;
    return live.mask!=0;
}
void process_events(void *self) __asm__("_ZN11TouchDevice13processEventsEv");
void process_events(void *self) {
    static void (*next)(void*);
    static void (*cancel_all)(void*);
    static double *scale;
    if (!next) {
        next=dlsym(RTLD_NEXT,"_ZN11TouchDevice13processEventsEv");
        cancel_all=dlsym(RTLD_NEXT,"_ZN11TouchDevice20cancelAllTouchEventsEv");
        scale=dlsym(RTLD_DEFAULT,"_ZN13DisplayDevice11windowScaleE");
    }
    if (!touch_driver || self!=desktop_touch) { next(self); return; }
    TouchFrame frame;
    for (int count=0;count<8;count++) {
        if (!read_frame(&frame)) {
            if (!count) next(self);
            break;
        }
        bool cancel=frame.mask<0;
        if (cancel) {
            frame.mask=0;
            if (live.mask && cancel_all) cancel_all(self);
        }
        double ratio=scale && *scale>.1 && *scale<4 ? *scale : 1;
        visible=live.mask|frame.mask;
        for (int i=0;i<CONTACTS;i++) {
            int bit=1<<i;
            if (!(visible & bit)) continue;
            int *pos=live.xy+2*i;
            if (frame.mask & bit) {
                if ((live.mask & bit) && pos[0]==frame.xy[2*i] && pos[1]==frame.xy[2*i+1]) continue;
                pos[0]=frame.xy[2*i]; pos[1]=frame.xy[2*i+1];
            }
            queue_event(touch_driver,i,(frame.mask & bit)!=0,
                        (int)(pos[0]/ratio+.5),(int)(pos[1]/ratio+.5),0);
        }
        live.mask=frame.mask;
        next(self);
        if (browser_frame) browser_frame(live.mask,cancel);
        visible=live.mask;
    }
}
