#include <windows.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
/* winlog.c - list and work the windows of a session that has no person in front of it.
 *
 * winlog dump             every visible window with its controls, once
 * winlog watch SECONDS    each line the first time it is seen, with the second it was seen in
 * winlog click HWND       press a button;  set HWND TEXT  fill a field;  msg HWND MSG W L  any message
 * winlog press TITLE BUTTON SECONDS   wait for that window and press its button; returns 1 if it never came
 *
 * It drove FEAR's installer under Wine, and logs what the emulator and the game show on XP.
 * Build: i686-w64-mingw32-gcc -O1 -mcrtdll=msvcrt-os -o winlog.exe winlog.c  (XP x64 has msvcrt.dll only)
 */
static unsigned seen[4096], nseen; static int once; static DWORD t0;
static void out(const char *s){ unsigned h=5381,i; for(const char*q=s;*q;q++) h=h*33+(BYTE)*q;
 if(once){ for(i=0;i<nseen;i++) if(seen[i]==h) return; if(nseen<4096) seen[nseen++]=h; printf("t=%lu ",(GetTickCount()-t0)/1000);} fputs(s,stdout); }
static BOOL CALLBACK ch(HWND h, LPARAM p){ char t[300]="",c[60]=""; (void)p; if(!IsWindowVisible(h)) return 1;
 SendMessageTimeoutA(h,WM_GETTEXT,300,(LPARAM)t,SMTO_ABORTIFHUNG,1000,0); GetClassNameA(h,c,60); for(char*q=t;*q;q++) if(*q<' ')*q=' ';
 t[290]=0; {char b[600]; snprintf(b,600,"   %p id=%d %s%s [%s] chk=%d\n",(void*)h,GetDlgCtrlID(h),c,IsWindowEnabled(h)?"":" (off)",t,!lstrcmpiA(c,"Button")?(int)SendMessageA(h,BM_GETCHECK,0,0):-1); out(b);} return 1; }
static BOOL CALLBACK tp(HWND h, LPARAM p){ char t[300]="",c[60]=""; DWORD o; (void)p; if(!IsWindowVisible(h)) return 1; GetWindowThreadProcessId(h,&o);
 GetWindowTextA(h,t,300); GetClassNameA(h,c,60); {char b[600]; snprintf(b,600,"%p pid=%lx %s [%s]\n",(void*)h,o,c,t); out(b);} EnumChildWindows(h,ch,0); return 1; }
int main(int n,char**a){ HWND h;
 if(n>4&&!strcmp(a[1],"press")){ for(int k=atoi(a[4])*2;k-->0;Sleep(500)) for(HWND w=0;(w=FindWindowExA(0,w,0,a[2]));) if((h=FindWindowExA(w,0,"Button",a[3]))){
   Sleep(1000); PostMessageA(h,BM_CLICK,0,0); printf("pressed %s in %s\n",a[3],a[2]); return 0; } printf("no %s\n",a[2]); return 1; }
 if(n>2&&!strcmp(a[1],"watch")){int k=atoi(a[2])*2;once=1;t0=GetTickCount();while(k-->0){EnumWindows(tp,0);fflush(stdout);Sleep(500);}return 0;} if(n<2||!strcmp(a[1],"dump")){EnumWindows(tp,0);return 0;}
 h=(HWND)(ULONG_PTR)strtoull(a[2],0,16);
 if(!strcmp(a[1],"click")) PostMessageA(h,BM_CLICK,0,0);
 else if(!strcmp(a[1],"check")) { SendMessageA(h,BM_SETCHECK,1,0); PostMessageA(GetParent(h),WM_COMMAND,GetDlgCtrlID(h),(LPARAM)h);}
 else if(!strcmp(a[1],"set")) { SendMessageA(h,WM_SETTEXT,0,(LPARAM)a[3]); PostMessageA(GetParent(h),WM_COMMAND,MAKEWPARAM(GetDlgCtrlID(h),EN_CHANGE),(LPARAM)h);}
 else if(!strcmp(a[1],"msg")) printf("%ld\n",(long)SendMessageA(h,strtoul(a[3],0,0),strtoul(a[4],0,0),strtoul(a[5],0,0)));
 return 0; }
