
## 2026-12-27

### Nueva versión ProxMenux v1.3.1

![ProxMenux 1.3.1](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_131.png)

ProxMenux 1.3.1 actualiza por completo las pilas de Nextcloud, Paperless, Tandoor e Immich de **OCI manager Apps** desde el menú, ProxMenux Monitor y las actualizaciones programadas. La post-instalación conserva los repositorios y los valores por defecto del kernel de cada host. ProxMenux Monitor puede escuchar en una sola dirección o solo en el host, detrás de un proxy inverso, y su Secure Gateway también puede funcionar como app OCI con la imagen oficial de Tailscale. Esta versión también refuerza los backups del host en ProxMenux Monitor, por lo que se recomienda actualizar.

Un agradecimiento especial a [@jcastro](https://github.com/jcastro), [@f3rs3n](https://github.com/f3rs3n), [@MaEscalanteHe](https://github.com/MaEscalanteHe) y [@WRCAs](https://github.com/WRCAs) por sus contribuciones, a Prerit Pathak y VulnCheck por reportar problemas de seguridad de forma responsable, y a todos los que han reportado un problema o probado los cambios.

---

## 📦 OCI manager Apps

- **Las pilas de Nextcloud, Paperless, Tandoor e Immich se actualizan por completo** (reportado en Telegram y en [#843](https://github.com/MacRimi/ProxMenux/issues/843)): una pila en la que una actualización anterior sustituyó solo algunos de sus contenedores se ofrece para actualizar en el menú, el Monitor y las actualizaciones programadas, y sus contenedores restantes se actualizan junto con el resto.
- **La marca de actualización de una pila sigue a sus miembros** (reportado en Telegram): cuando se actualiza un miembro de una pila, como la base de datos de Overleaf, el menú y el Monitor vuelven a comprobar la aplicación, así que su marca de actualización coincide con lo instalado.
- **Tailscale arranca con menos recursos**: las instalaciones nuevas de la app Tailscale usan 1 núcleo, 512 MB de memoria, un disco de 2 GB y un volumen de 1 GB para su estado.
- **El catálogo sigue la arquitectura del host** ([PR #867](https://github.com/MacRimi/ProxMenux/pull/867) y [PR #872](https://github.com/MacRimi/ProxMenux/pull/872), aportado por [@jcastro](https://github.com/jcastro)): el catálogo del Monitor y la búsqueda del menú usan el catálogo OCI activo y ofrecen solo las apps cuyas imágenes funcionan en el host. El catálogo del Monitor incluye listmonk ([PR #864](https://github.com/MacRimi/ProxMenux/pull/864)).
- **Dispositivos de sonido en apps OCI** ([#857](https://github.com/MacRimi/ProxMenux/issues/857)): las actualizaciones y Modificar conservan los nodos de sonido ALSA de un contenedor, tanto si se añadieron uno a uno como si `/dev/snd` llegó entero desde un archivo Compose.
- **Cambiar la etiqueta de imagen de una app** (nuevo, sugerido en la [discusión #812](https://github.com/MacRimi/ProxMenux/discussions/812)) ([PR #877](https://github.com/MacRimi/ProxMenux/pull/877), aportado por [@jcastro](https://github.com/jcastro)): Cambiar la etiqueta de la imagen, en Gestionar aplicaciones OCI instaladas del menú de ProxMenux, pasa una app OCI independiente compatible a otra etiqueta de la misma imagen, como una versión fija más nueva. Muestra la arquitectura y el digest antes de confirmar y se aplica como una actualización, con su backup, comprobación de salud y recuperación.
- **Las apps del catálogo siguen sus versiones nuevas**: Nutify, Authelia, Backrest, EMQX, HedgeDoc, Jaeger, Grafana Loki, Papyra, RustFS, Toxiproxy, Valkey, VictoriaLogs y Dell iDRAC Fan Controller se instalan desde su etiqueta móvil, y Apache Guacamole, Icecast, Typesense, CopyParty, Index-TTS, OpenClaw y TurboDiffusion siguen sus versiones publicadas, así que el menú y el Monitor ofrecen cada versión nueva. Una app instalada antes en una versión fija se pasa con Cambiar la etiqueta de la imagen, y el Monitor muestra la versión que ejecuta una app que sigue sus versiones.
- **Informes de compilación externos para apps OCI** (nuevo, sugerido en la [discusión #778](https://github.com/MacRimi/ProxMenux/discussions/778)) ([PR #926](https://github.com/MacRimi/ProxMenux/pull/926), aportado por [@jcastro](https://github.com/jcastro)): la pestaña Actualizaciones de una app OCI de un solo contenedor puede mostrar el resultado de un informe externo de compilación y pruebas, un archivo JSON local propiedad de root que escribe tu propio sistema de compilación, comprobado frente a la imagen instalada. Es solo informativo y nunca cambia las actualizaciones; el README del Monitor describe el formato.
- **Variables escritas como líneas lxc.environment** (reportado en Telegram): una variable añadida a mano en Proxmox con la línea clásica `lxc.environment: NOMBRE=valor`, como muestran muchas guías de Vaultwarden, se toma en las actualizaciones y en Modificar como variable de la app, igual que `lxc.environment.runtime`, sin mostrar su valor, así que las actualizaciones y Modificar siguen adelante.
- **Las comprobaciones de salud de las pilas respetan el tiempo de arranque** ([PR #898](https://github.com/MacRimi/ProxMenux/pull/898), aportado por [@jcastro](https://github.com/jcastro)): las comprobaciones de salud por comando de los miembros de pilas nativas usan el tiempo de arranque que le queda al servicio, la comprobación se detiene cuando ese tiempo se agota y un resultado tardío no da por listo al miembro.
- **Aplicaciones nuevas en hosts ARM** ([PR #899](https://github.com/MacRimi/ProxMenux/pull/899), aportado por [@jcastro](https://github.com/jcastro)): el contador de Aplicaciones nuevas del menú cuenta solo las apps que el host puede ejecutar, así que desaparece al abrir la lista.
- **Validaciones de la comunidad** ([PR #871](https://github.com/MacRimi/ProxMenux/pull/871), [PR #878](https://github.com/MacRimi/ProxMenux/pull/878) y [PR #900](https://github.com/MacRimi/ProxMenux/pull/900), aportado por [@jcastro](https://github.com/jcastro)): nextDash, OpenTodo, Cloudreve, Poznote, Actual Budget, Gotify y Mailpit aparecen como *Verificado* tras pruebas de la comunidad de su instalación, reinicio y restauración.

## 🧭 Catálogo OCI — aplicaciones nuevas

- **Paperless-GPT llega al catálogo** (sugerido en la [discusión #440](https://github.com/MacRimi/ProxMenux/discussions/440)) ([PR #882](https://github.com/MacRimi/ProxMenux/pull/882), aportado por [@jcastro](https://github.com/jcastro)): sugiere títulos, etiquetas, fechas y corresponsales y aplica OCR con un modelo de visión a una biblioteca de Paperless-ngx existente, a través de su API. La instalación pide la dirección y el token de API de Paperless-ngx, y un modelo de texto y su proveedor, y no instala Paperless-ngx ni un servidor de modelos. Su interfaz no tiene inicio de sesión, así que debe usarse en una red de confianza o detrás de un proxy inverso con autenticación.

## 🔒 Seguridad

- **Los backups del host y las notificaciones se refuerzan** (reportado por Prerit Pathak y VulnCheck): los destinos de Borg y PBS, las tareas de backup y las claves SSH comprueban cada valor antes de guardarlo, cada contraseña o clave guardada se usa solo con el servidor y el certificado para los que se guardó, y las notificaciones leen el journal del sistema de una forma más segura.
- **La administración de los backups del host requiere un administrador**: añadir o cambiar destinos de backup y servidores PBS, restaurar o descargar un backup del host, y configurar, cambiar o descargar la clave de cifrado de PBS requieren una cuenta de administrador. Los demás perfiles con permiso de backup hacen sus backups en los destinos que guardó un administrador.

## 🖥️ ProxMenux Monitor

- **Dirección de escucha** (nuevo): Ajustes → Dirección de escucha del Monitor, en el menú de ProxMenux, define dónde acepta conexiones el Monitor: en todas las interfaces (la opción por defecto), en una dirección del host o solo en el host, detrás de un proxy inverso. Los scripts de ProxMenux del host siguen llegando al Monitor en 127.0.0.1.
- **SR-IOV en la iGPU Intel** (nuevo): Intel iGPU SR-IOV, en el menú de GPU y en la tarjeta de la GPU del Monitor, divide una iGPU Intel compatible (de Tiger Lake a Panther Lake, en Proxmox VE con kernel 7.0 o posterior) en hasta 7 GPU virtuales para VMs, con el driver del propio kernel. La iGPU sigue disponible para el host y sus contenedores LXC, y todo se deshace desde el mismo sitio.
- **GPU Intel con el driver xe**: el Monitor muestra el uso, los motores, los procesos y el consumo de una GPU Intel que usa xe, igual que con i915.
- **Se notifica cada inicio de sesión fallido** (reportado en Telegram): cada inicio de sesión fallido por SSH, en la interfaz web o la API de Proxmox VE en cualquier realm, en ProxMenux Monitor, con su, con sudo o en una consola local es una notificación propia, que se envía al momento con el usuario y su origen.
- **Las sesiones de Proxmox VE se renuevan sin fallos** ([PR #855](https://github.com/MacRimi/ProxMenux/pull/855), aportado por [@f3rs3n](https://github.com/f3rs3n)): el Monitor renueva una sesión de Proxmox VE solo mientras tienes la sesión iniciada, y una renovación rechazada muestra la pantalla de inicio de sesión.
- **Secure Gateway en un LXC o como app OCI** (nuevo, sugerido en [#853](https://github.com/MacRimi/ProxMenux/issues/853)): la página de Seguridad instala Secure Gateway como el LXC de Alpine, la opción por defecto, o como app OCI con la imagen oficial de Tailscale, configurada como la documenta Tailscale. Una app Tailscale instalada desde el catálogo también se gestiona como puerta de enlace. Desplegar, conectar o cambiar la clave de una puerta de enlace requiere una cuenta de administrador.
- **Comprobar ahora las actualizaciones del host** (nuevo, sugerido en [#841](https://github.com/MacRimi/ProxMenux/issues/841)) ([PR #912](https://github.com/MacRimi/ProxMenux/pull/912), aportado por [@jcastro](https://github.com/jcastro)): la fila Actualizaciones disponibles del panel y la lista de actualizaciones refrescan bajo demanda las listas de paquetes del host y vuelven a contar las actualizaciones.
- **Un kernel a medio instalar se indica como causa**: cuando un paquete del kernel está a medio instalar o configurar, la comprobación de reinicio de Actualizaciones del sistema lo indica y propone `dpkg --configure -a` para terminar la instalación.
- **El terminal de un LXC muestra cualquier prompt** ([#844](https://github.com/MacRimi/ProxMenux/issues/844)): el terminal de un contenedor muestra su prompt sea cual sea su formato, como el `~ #` por defecto de Alpine.
- **Una barra de teclas del terminal en cualquier dispositivo** (nuevo, sugerido en [#916](https://github.com/MacRimi/ProxMenux/issues/916)) ([PR #919](https://github.com/MacRimi/ProxMenux/pull/919) y [PR #937](https://github.com/MacRimi/ProxMenux/pull/937), aportado por [@jcastro](https://github.com/jcastro)): la pestaña Terminal, la consola de los LXC y las ventanas de scripts interactivos comparten la barra con ESC, TAB, SPACE, flechas, Enter y atajos de Ctrl, que aparece en móviles y tabletas táctiles. Ajustes → Miscelánea puede mostrarla también en el escritorio; la preferencia se aplica al navegador actual.
- **Los eventos de Proxmox siguen el periodo de los registros** (reportado en la [discusión #103](https://github.com/MacRimi/ProxMenux/discussions/103)) ([PR #915](https://github.com/MacRimi/ProxMenux/pull/915), aportado por [@jcastro](https://github.com/jcastro)): la página Registros del sistema muestra, cuenta y exporta los eventos de Proxmox solo del periodo seleccionado, como las entradas del journal. Si solo fallan los eventos, las entradas del journal se siguen cargando y exportando, con un aviso.
- **Las actualizaciones de Docker siguen a las etiquetas republicadas** ([#852](https://github.com/MacRimi/ProxMenux/issues/852)): una imagen cuya etiqueta se ha republicado con la misma compilación no se muestra como actualización.
- **Sin actualización beta pendiente tras dejar la beta** (reportado en [#936](https://github.com/MacRimi/ProxMenux/issues/936)): cuando el host deja la beta, el Monitor retira la actualización beta pendiente.
- **La información de actualizaciones de los LXC se mantiene al día** (nuevo) ([PR #816](https://github.com/MacRimi/ProxMenux/pull/816), aportado por [@MaEscalanteHe](https://github.com/MaEscalanteHe)): Ajustes → Detección de actualización de LXC programa la comprobación automática cada 6, 12 o 24 horas, con una hora de inicio opcional, y conserva la programación al reiniciar el Monitor. Comprobar ahora, un icono junto al título de VM y LXC, ejecuta al momento la comprobación completa para los usuarios que pueden aplicar actualizaciones, con una espera de 5 minutos entre comprobaciones y sin arrancar contenedores detenidos. Los paquetes actualizados dentro de un LXC fuera de ProxMenux, por ejemplo con `apt upgrade`, dejan de contarse en pocos minutos.
- **Los recuentos de seguridad de los LXC siguen a la última comprobación** ([PR #910](https://github.com/MacRimi/ProxMenux/pull/910), aportado por [@jcastro](https://github.com/jcastro)): mientras una comprobación de actualizaciones de un LXC ha fallado o está pendiente, el Monitor oculta el número de actualizaciones de seguridad de la comprobación anterior, y una comprobación correcta muestra el nuevo.
- **Actualizaciones de los LXC en la API** ([#854](https://github.com/MacRimi/ProxMenux/issues/854)): la referencia de la API documenta los campos de actualización de `GET /api/vms`, y la guía de Home Assistant añade sensores para las actualizaciones de apps y del sistema de los LXC.
- **Plan de instalación OCI en la API** (nuevo) ([PR #861](https://github.com/MacRimi/ProxMenux/pull/861) y [PR #876](https://github.com/MacRimi/ProxMenux/pull/876), aportado por [@jcastro](https://github.com/jcastro)): `GET /api/catalog/oci-install-plan` comprueba en un nodo una selección de hasta 50 aplicaciones OCI antes de abrir el asistente, sin guardar respuestas ni iniciar instalaciones. Requiere acceso a Menux y el permiso `execute`, y devuelve cada app en el orden elegido como `installed`, `duplicate`, `unavailable` o `needs_input`; una instalación que aún se está registrando queda fuera de la lista interactiva.
- **Exigir OpenID Connect** (nuevo) ([PR #858](https://github.com/MacRimi/ProxMenux/pull/858), aportado por [@jcastro](https://github.com/jcastro)): un administrador que ha iniciado sesión con OpenID Connect puede hacer que sea la única forma de entrar en el Monitor. Se bloquean el inicio de sesión con contraseña y con Proxmox VE, y el menú de ProxMenux en el host puede restablecer el inicio con contraseña si falla el proveedor.
- **Columna Imagen / SO** (nuevo, sugerido en [#918](https://github.com/MacRimi/ProxMenux/issues/918)) ([PR #921](https://github.com/MacRimi/ProxMenux/pull/921), aportado por [@jcastro](https://github.com/jcastro) y [@WRCAs](https://github.com/WRCAs)): la lista de VM y LXC puede mostrar la columna opcional Imagen / SO, oculta por defecto. Las apps OCI muestran su repositorio y su etiqueta exacta, con la referencia completa al pasar el cursor, los LXC su distribución (Debian, Ubuntu, Alpine o basada en Debian) si la Detección de actualización de LXC está activada, y las VMs el sistema operativo que indica el agente de QEMU, que se lee en segundo plano y nunca al abrir la lista.
- **Pestaña Archivos en los contenedores LXC** (nuevo) ([PR #860](https://github.com/MacRimi/ProxMenux/pull/860), [PR #875](https://github.com/MacRimi/ProxMenux/pull/875), [PR #880](https://github.com/MacRimi/ProxMenux/pull/880), [PR #888](https://github.com/MacRimi/ProxMenux/pull/888), [PR #902](https://github.com/MacRimi/ProxMenux/pull/902), [PR #903](https://github.com/MacRimi/ProxMenux/pull/903), [PR #913](https://github.com/MacRimi/ProxMenux/pull/913), [PR #923](https://github.com/MacRimi/ProxMenux/pull/923), [PR #929](https://github.com/MacRimi/ProxMenux/pull/929), [PR #933](https://github.com/MacRimi/ProxMenux/pull/933) y [PR #934](https://github.com/MacRimi/ProxMenux/pull/934), aportado por [@jcastro](https://github.com/jcastro)): un administrador puede ver, en solo lectura, registros y archivos del sistema seleccionados de un LXC en marcha, agrupados en carpetas plegables, y buscar en ellos con un contador de coincidencias y controles de siguiente y anterior. Se resaltan las claves de configuración, los niveles de los registros y un campo JSON, YAML o clave=valor por línea de registro, un registro se puede seguir cada cinco segundos y las líneas visibles o filtradas se descargan como texto plano. El registro del sistema (journal de systemd) se abre bajo demanda con hasta las últimas 200 entradas como texto plano, que se pueden filtrar por servicio y prioridad exacta; la búsqueda, el seguimiento y la descarga respetan los filtros. Editar copia cambia en el navegador hasta las primeras 200 líneas de un archivo del sistema, recorre las coincidencias exactas y reemplaza la seleccionada o todas, compara la copia editada con la vista original y descarga el resultado como copia local; en el contenedor no se escribe nada. Las vistas incluyen los archivos de versión, configuración regional y shells de la distribución, el registro del kernel y los registros de paquetes de APT, dpkg, APK y pacman.
- **Diario de las VMs Linux** (nuevo) ([PR #927](https://github.com/MacRimi/ProxMenux/pull/927), aportado por [@jcastro](https://github.com/jcastro)): la pestaña Diario de la VM de una VM Linux en marcha permite a un administrador leer bajo demanda hasta las últimas 200 entradas del journal a través del agente de QEMU, con filtros de servicio y prioridad, actualización, seguimiento y descarga. El agente debe estar habilitado, y abrir la VM no ejecuta nada dentro de ella.
- **Verificación de PBS, comparación de configuración y cambios de paquetes en la pestaña Backups** (nuevo) ([PR #904](https://github.com/MacRimi/ProxMenux/pull/904), [PR #907](https://github.com/MacRimi/ProxMenux/pull/907), [PR #909](https://github.com/MacRimi/ProxMenux/pull/909), [PR #911](https://github.com/MacRimi/ProxMenux/pull/911), [PR #914](https://github.com/MacRimi/ProxMenux/pull/914) y [PR #925](https://github.com/MacRimi/ProxMenux/pull/925), aportado por [@jcastro](https://github.com/jcastro)): cada backup de PBS de una VM o un LXC muestra el último resultado de verificación que indica PBS (correcta, fallida o sin resultado), y al actualizar la lista se sustituye. Comparar configuración indica qué opciones se han añadido, cambiado o eliminado entre un backup seleccionado y la configuración actual u otro backup de la misma VM o el mismo LXC, nunca sus valores; requiere el permiso de backup y rechaza un backup que pertenezca a otra VM u otro LXC. Una lectura incompleta o no disponible de un almacenamiento se distingue de una lista vacía, y una lista que se conserva tras un fallo al actualizar se marca como desactualizada. En un LXC Debian o Ubuntu en marcha, un administrador también puede leer en dpkg.log las operaciones de paquetes (instalaciones, actualizaciones y eliminaciones) posteriores al backup seleccionado, hasta las últimas 200.
- **Paquetes de los LXC en Auditoría e informes** (nuevo) ([PR #859](https://github.com/MacRimi/ProxMenux/pull/859) y [PR #874](https://github.com/MacRimi/ProxMenux/pull/874), aportado por [@jcastro](https://github.com/jcastro)): una auditoría puede comprobar hasta 8 LXC Debian y Ubuntu seleccionados en busca de paquetes de imagen del kernel instalados y de paquetes a medio instalar o configurar, y señala Docker Engine instalado en un LXC privilegiado.
- **Soporte del sistema y servicios de los LXC en Auditoría e informes** (nuevo) ([PR #879](https://github.com/MacRimi/ProxMenux/pull/879), [PR #885](https://github.com/MacRimi/ProxMenux/pull/885), [PR #887](https://github.com/MacRimi/ProxMenux/pull/887), [PR #891](https://github.com/MacRimi/ProxMenux/pull/891), [PR #892](https://github.com/MacRimi/ProxMenux/pull/892), [PR #894](https://github.com/MacRimi/ProxMenux/pull/894) y [PR #928](https://github.com/MacRimi/ProxMenux/pull/928), aportado por [@jcastro](https://github.com/jcastro)): en los LXC seleccionados también se comprueba si el soporte estándar de su versión de Debian o Ubuntu ha terminado o termina en los próximos 90 días, el estado del servicio Fail2ban con el número de jails y de bloqueos activos (una fila por LXC), los procesos terminados por falta de memoria (OOM kills del cgroup), los servicios de systemd con fallos y los servicios a la espera de otro reinicio automático tras fallos repetidos.
- **Acceso y seguridad de los LXC en Auditoría e informes** (nuevo) ([PR #889](https://github.com/MacRimi/ProxMenux/pull/889), [PR #890](https://github.com/MacRimi/ProxMenux/pull/890), [PR #895](https://github.com/MacRimi/ProxMenux/pull/895), [PR #896](https://github.com/MacRimi/ProxMenux/pull/896), [PR #897](https://github.com/MacRimi/ProxMenux/pull/897) y [PR #908](https://github.com/MacRimi/ProxMenux/pull/908), aportado por [@jcastro](https://github.com/jcastro)): en los LXC seleccionados también se comprueban la política global de acceso SSH como root, las cadenas de entrada de nftables, los servicios TCP en todas las interfaces, las cuentas con contraseña local vacía, y el índice de endurecimiento, los avisos y la antigüedad de un informe de Lynis existente, que nunca se instala ni se ejecuta. También se cuentan los mensajes de fallo de autenticación SSH entre las últimas 200 entradas del registro del sistema etiquetadas como OpenSSH. Cada comprobación de los LXC solo lee dentro de contenedores en marcha y no guarda la salida en bruto, direcciones IP, puertos ni nombres de cuenta.
- **Comprobaciones de VMs Linux en Auditoría e informes** (nuevo) ([PR #930](https://github.com/MacRimi/ProxMenux/pull/930), [PR #931](https://github.com/MacRimi/ProxMenux/pull/931), [PR #932](https://github.com/MacRimi/ProxMenux/pull/932) y [PR #935](https://github.com/MacRimi/ProxMenux/pull/935), aportado por [@jcastro](https://github.com/jcastro)): una auditoría puede comprobar a través del agente de QEMU hasta 8 VMs Linux en marcha seleccionadas expresamente: el fin del soporte estándar de su versión de Debian o Ubuntu, los servicios de systemd con fallos y los servicios a la espera de otro reinicio automático tras fallos repetidos. Leer el resumen de un informe de Lynis existente es opcional en cada VM, y Lynis nunca se instala ni se ejecuta. Las comprobaciones solo leen y no guardan nombres de servicios ni la salida en bruto.
- **Actividad de los LXC y exclusiones del backup en las comparaciones de auditorías** (nuevo) ([PR #881](https://github.com/MacRimi/ProxMenux/pull/881), [PR #883](https://github.com/MacRimi/ProxMenux/pull/883), [PR #893](https://github.com/MacRimi/ProxMenux/pull/893), [PR #901](https://github.com/MacRimi/ProxMenux/pull/901) y [PR #924](https://github.com/MacRimi/ProxMenux/pull/924), aportado por [@jcastro](https://github.com/jcastro)): Auditoría e informes muestra, si se activa en un LXC, la caducidad de su certificado TLS predeterminado en 127.0.0.1:443. También muestra la hora estimada de inicio de cada LXC seleccionado y, si coincide con una tarea de inicio o reinicio de Proxmox completada, el tipo de tarea. Al comparar una auditoría con su referencia se indican las opciones de los LXC que han cambiado, como un montaje o una interfaz de red, un reinicio o una sustitución del contenedor, y los procesos nuevos que ha matado el OOM desde la referencia mientras el host y el contenedor siguen en marcha. También se enumeran los discos de VM y los puntos de montaje de LXC excluidos del backup que no figuraban en la auditoría de referencia.
- **Backups locales sin VMID registrado** (nuevo) ([PR #884](https://github.com/MacRimi/ProxMenux/pull/884) y [PR #906](https://github.com/MacRimi/ProxMenux/pull/906), aportado por [@jcastro](https://github.com/jcastro)): Auditoría e informes enumera, solo a título informativo, los archivos de vzdump locales cuyo VMID no corresponde a ninguna VM ni LXC del clúster, y no elimina nada. Se omiten PBS y los almacenamientos compartidos y remotos, y una lista dudosa de VMs y LXC o un clúster sin quórum dejan la comprobación sin verificar. La antigüedad de los backups y la verificación de PBS se asocian por tipo y VMID, de modo que un LXC que reutiliza el VMID de una VM eliminada, o una VM que reutiliza el de un LXC eliminado, no toma sus backups, y los archivos de backup del host y los nombres ilegibles en plugins de almacenamiento de terceros no cuentan como backup ausente de una VM o un LXC.
- **Capacidad total de ZFS** ([PR #865](https://github.com/MacRimi/ProxMenux/pull/865), aportado por [@jcastro](https://github.com/jcastro)): el Resumen del sistema y la página Almacenamiento muestran el espacio total, asignado y libre de todos los pools ZFS importados.
- **Valores por defecto del cortafuegos** ([PR #862](https://github.com/MacRimi/ProxMenux/pull/862), aportado por [@jcastro](https://github.com/jcastro)): los ajustes del cortafuegos de una VM o un LXC muestran qué opciones activa Proxmox por defecto.
- **Recuentos en cada idioma** ([PR #863](https://github.com/MacRimi/ProxMenux/pull/863), aportado por [@jcastro](https://github.com/jcastro)): los recuentos de discos y de VMs y LXC en marcha siguen las reglas de plural de cada idioma.
- **Cada intento fallido se cuenta una vez** ([PR #873](https://github.com/MacRimi/ProxMenux/pull/873), aportado por [@f3rs3n](https://github.com/f3rs3n)): el recuento de inicios de sesión fallidos de las últimas 24 horas en el estado de salud cuenta cada intento una sola vez.

## 💿 Máquinas virtuales

- **Almacenamiento para las ISO** ([PR #866](https://github.com/MacRimi/ProxMenux/pull/866), aportado por [@jcastro](https://github.com/jcastro)): el asistente de VM pregunta en qué almacenamiento ISO de Proxmox se guardan las nuevas descargas de Linux, NAS y VirtIO, y crea ahí las ISO de Windows desde UUP Dump.

## 🔧 Post-instalación

- **Los repositorios se quedan como los tienes**: la actualización del sistema de los scripts automático y personalizable comprueba los repositorios de la misma forma que Actualización del sistema Proxmox. Un host con suscripción activa conserva sus repositorios enterprise, en un host sin suscripción se pregunta al usuario antes de pasar a no-subscription, y las fuentes de Debian conservan sus mirrors, sus backports y sus líneas deb-src. Una línea deb-src, o una línea con opciones entre corchetes, nunca se toma por un duplicado de otra fuente.
- **Se conservan los valores por defecto más altos del kernel**: los límites del sistema dejan `fs.file-max` y `fs.nr_open` en los valores del kernel, y los ajustes de memoria dejan `vm.max_map_count` en el valor de la distribución (1048576 en Proxmox VE 9). El Monitor ofrece actualizar ambas optimizaciones.
- **Las conexiones salientes conservan el rango de puertos por defecto**: las optimizaciones de red dejan `ip_local_port_range` en 32768-60999, así que las conexiones salientes no ocupan los puertos en los que escuchan las consolas VNC, SPICE y NUT.
- **La recuperación tras un kernel panic solo configura el reinicio**: los volcados de memoria (core dumps) se quedan donde los pone el sistema. El script automático reinicia el host 10 segundos después de un kernel panic; la opción del script personalizable también lo reinicia ante un kernel oops o un bloqueo total (hard lockup).
- **IOMMU/VFIO solo activa el passthrough**: la opción activa IOMMU y los módulos VFIO sin `pcie_acs_override` y sin bloquear los drivers de GPU en todo el host, así que una GPU que usan el host o los contenedores LXC sigue funcionando. Asignar una GPU a una VM gestiona solo los drivers de esa GPU.
- **Se reconocen las optimizaciones de ProxMenux 1.1.x** ([PR #840](https://github.com/MacRimi/ProxMenux/pull/840), aportado por [@f3rs3n](https://github.com/f3rs3n)): los perfiles de límites del sistema y de logrotate que escribió el script personalizable de la 1.1.x se reconocen por su contenido exacto, así que el Monitor ofrece sus actualizaciones.
- **El script automático dice lo que hace**: su confirmación enumera los pasos que se ejecutan e indica que los cambios de repositorios se conservan cuando se revierten las optimizaciones. El script registra su paso de repositorios, así que el Monitor muestra esa optimización como aplicada tras una ejecución. Desinstalar ProxMenux enumera las optimizaciones que siguen aplicadas, que se quedan en su sitio, antes de continuar.

## 2026-12-20

### Nueva versión ProxMenux v1.3.0

![ProxMenux 1.3.0](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_130.png)

ProxMenux 1.3.0 crea máquinas virtuales listas en un minuto, a partir de las imágenes cloud oficiales de ocho distribuciones o de plantillas de Linux y Windows, en el menú y en ProxMenux Monitor. El Administrador de discos sustituye y duplica en espejo ahora los discos de un pool raíz ZFS, y el Monitor incorpora plugins, con EasyZFS dentro de la página Almacenamiento, un cortafuegos para cada VM y LXC, el análisis y la limpieza del almacenamiento, y una página Hardware que dibuja las ranuras de memoria y vigila cada procesador.

**OCI manager Apps** conserva lo que cambias en Proxmox en cada actualización, recupera las operaciones interrumpidas sin perder datos, puede bloquear las actualizaciones de una aplicación sin dejar de anunciarlas y añade 27 aplicaciones. Esta versión también refuerza ProxMenux Monitor en varios puntos, por lo que se recomienda actualizar.

Un agradecimiento especial a [@jcastro](https://github.com/jcastro), [@Vaso73](https://github.com/Vaso73), [@WRCAs](https://github.com/WRCAs), [@f3rs3n](https://github.com/f3rs3n), [@grumlu](https://github.com/grumlu), [@MondoBoricua](https://github.com/MondoBoricua), [@giuseppe99barchetta](https://github.com/giuseppe99barchetta) y [@gnacho](https://github.com/gnacho) por sus contribuciones, traducciones y revisiones, a Nguyễn Hưng por reportar un problema de seguridad de forma responsable, y a todos los que han reportado un problema o probado los cambios.

---

## 🔒 Seguridad

- **Una clave de IA guardada solo se envía a la dirección con la que se guardó** (reportado por Nguyễn Hưng): probar la conexión o cargar los modelos de Ollama o de un endpoint OpenAI personalizado con la clave enmascarada ya no envía la clave guardada a otra dirección que indique la petición, y cambiar esa dirección en los ajustes obliga a escribir la clave de nuevo.
- **Los scripts que se ejecutan desde el Monitor solo aceptan sus propios parámetros**: el Monitor ejecuta solo los scripts que usan sus páginas, cada uno con los parámetros que declara. Rechaza las variables que cambian cómo arranca el shell, y cada ejecución necesita el permiso de la página que la pide. Eliminar una aplicación OCI requiere administración, igual que una opción de ProxMenux abierta desde el Catálogo, ya que abre el menú completo. Se elimina una interfaz antigua de ejecución de scripts que ninguna página usaba.
- **Las rutas internas del Monitor solo responden al host**: los eventos que los scripts del host envían al Monitor, como un aviso de apagado, llevan un token que solo root puede leer. Una petición que llega a través de un proxy inverso en el mismo host se rechaza.
- **Las cuentas de solo lectura ven los nombres de las variables, nunca sus valores**: los detalles de un contenedor muestran los nombres de sus variables sin sus valores, ya que las aplicaciones OCI guardan ahí sus contraseñas. El registro de consola de un LXC y los registros de una aplicación OCI requieren el permiso *Controlar VMs y LXC*.
- **Una imagen o un contenedor no pueden dirigir el instalador en el host**: los enlaces que trae una imagen se siguen dentro de su propio sistema de archivos y nunca hacia el host. Una recuperación toma de la copia del registro dentro de un contenedor solo los ajustes de seguridad que confirma la configuración restaurada, y carga solo los módulos del kernel que indican el catálogo o el host. La clave de autenticación de Tailscale de Secure Gateway llega a su contenedor a través de un archivo, nunca por una línea de comandos.
- **Un archivo de inicio de sesión del Monitor dañado mantiene el Monitor cerrado**: el Monitor guarda su archivo de inicio de sesión en un solo paso, así que nunca queda escrito a medias. Un archivo que no puede leer mantiene cerradas todas las páginas y nunca se sobrescribe, en lugar de permitir que cualquiera elija cómo se accede al Monitor; la pantalla de inicio de sesión lo indica, y «Restablecer la contraseña de ProxMenux Monitor» en el menú aparta el archivo y empieza de nuevo con un código de configuración nuevo.

## 📦 OCI manager Apps — instalación y actualizaciones

- **Bloquea las actualizaciones de imagen de una aplicación** ([#828](https://github.com/MacRimi/ProxMenux/issues/828), solicitado por [@WRCAs](https://github.com/WRCAs), [PR #832](https://github.com/MacRimi/ProxMenux/pull/832), aportado por [@jcastro](https://github.com/jcastro)): el menú OCI, la línea de comandos (`--action block-updates` y `unblock-updates`) y el Monitor pueden bloquear las actualizaciones de imagen manuales, por lotes y programadas de toda una aplicación, pilas incluidas. Las comprobaciones de actualizaciones y los avisos siguen funcionando, una ejecución programada bloqueada se registra como omitida, y al desbloquear se conserva la programación.
- **Una actualización conserva lo que cambiaste en Proxmox**: antes de actualizar, una aplicación incorpora a su registro lo que se cambió en Proxmox, como ya hacía OCI Manage: discos movidos a otro almacenamiento o ampliados, directorios del host cambiados o puestos en solo lectura, montajes y dispositivos añadidos o quitados, variables (también cuando Proxmox VE 9.3 las reescribe en una sola línea `env`), discos desconectados y líneas `lxc.*` sin procesar. Ahora ocurre empiece como empiece la actualización, desde el menú, el Monitor o una actualización programada, y la actualización enumera lo que ha conservado. Un cambio que no se puede conservar con seguridad, como un volumen de datos eliminado, sigue deteniéndola.
- **Los ajustes cambiados en Proxmox se quedan con la aplicación**: funciones como fuse o keyctl, el usuario y el grupo con los que arranca la aplicación, su señal de parada y un comando de inicio definido a mano se conservan en las actualizaciones y en las opciones del catálogo de Modificar. Volver a poner el comando de inicio propio de la imagen hace que las actualizaciones sigan de nuevo a la imagen. Las variables que contienen la dirección del contenedor siguen una nueva IP fija salvo que se hayan editado a mano, y los ids de usuario definidos con PUID/PGID tienen prioridad sobre el propietario de los volúmenes de datos que indica la receta. Un comando de inicio con argumentos adicionales en Immich, Nextcloud, Paperless o Tandoor ya no detiene una actualización de la pila.
- **Los cambios hechos en Proxmox ya no detienen una actualización**: un disco ampliado en una fracción de GiB, dispositivos como /dev/net/tun, /dev/fuse o /dev/kvm, opciones de montaje como acl o noatime en un disco o en el disco raíz, líneas USB y líneas `lxc.*` sin procesar escritas a mano, y un disco de datos opcional retirado de su ruta se conservan en las actualizaciones y en la recuperación. Quitar un disco o una carpeta de una ruta que la aplicación necesita se sigue rechazando antes de detener la aplicación.
- **Se conserva un volumen sustituido por un directorio del host en Proxmox** ([#765](https://github.com/MacRimi/ProxMenux/issues/765), solicitado por [@SystemIdleProcess](https://github.com/SystemIdleProcess)): cuando un volumen de una app OCI se cambia a mano por una carpeta del host, como una carpeta compartida de un NAS montada en Proxmox, Actualizar y Modificar lo incorporan al registro de la app tras una confirmación, conservan las opciones `shared` y `replicate` del montaje y dejan el disco anterior en Proxmox como no usado.
- **Se conservan los volúmenes excluidos de los backups** (reportado en Telegram): un volumen de Proxmox de una aplicación OCI con Backup desmarcado, como uno para archivos temporales, ya no detiene una actualización con *Proxmox volume adoption requires backup=1*. ProxMenux respeta la elección hecha en Proxmox, y marcar o desmarcar Backup allí se incorpora al registro. Si una actualización falla, la recuperación devuelve ese volumen tal como está, con su contenido actual, en lugar del volumen vacío que crea Proxmox al restaurar el backup.
- **Un usuario de la aplicación cambiado se lleva sus datos**: cuando se cambia en Proxmox PUID/PGID o el usuario de inicio, una actualización pasa al nuevo usuario los archivos de los volúmenes de datos que aún pertenecen al anterior, y deja como están los archivos de otros usuarios, los enlaces y otros montajes. Un usuario no válido se rechaza antes de detener la aplicación.
- **Los contenedores privilegiados admiten cualquier ID de usuario**: en un contenedor privilegiado se aceptan PUID y PGID por encima de 65535, y un valor que no es un número se indica como tal.
- **Los ajustes pendientes de un reinicio detienen una operación antes de empezar**: un cambio que Proxmox deja pendiente hasta que el contenedor se reinicia, como un punto de montaje retirado de un contenedor en marcha, ya no se toma como un cambio del usuario. Actualizar y Modificar indican el ajuste y piden reiniciar el contenedor o deshacer el cambio, sin modificar nada.
- **Modificar conserva la imagen GPU de una aplicación**: aplicar la plantilla actual del catálogo en Modificar mantiene la imagen del perfil de GPU en uso, como la imagen CUDA de llama.cpp, en lugar de volver a la de CPU.
- **Modificar funciona en aplicaciones con una GPU añadida en Modificar**: Modificar ya no se niega con *Los cambios requieren el instalador de la aplicación* a cambiar una variable, la red o los recursos de una aplicación cuya GPU usa el mismo grupo dentro del contenedor que en el host, como una aplicación de linuxserver.io con `/dev/dri/renderD128` (reportado con ScummVM).
- **Las aplicaciones NVIDIA se actualizan después de un cambio hecho en Proxmox**: una aplicación con el runtime de NVIDIA en un contenedor no privilegiado, como llama.cpp, ya no se detiene con `KeyError: '_nvidia_runtime'` al Actualizar o Modificar después de cambiar en Proxmox su disco, un punto de montaje, la red o una variable; el cambio se incorpora a la aplicación y se conservan los datos de NVIDIA.
- **Todas las variables a la vez** ([#792](https://github.com/MacRimi/ProxMenux/issues/792), sugerido por [@b52src](https://github.com/b52src)): Modificar, en el menú y en el Monitor, puede abrir las variables de una aplicación o de un contenedor de una pila como texto NOMBRE=valor, donde se pueden pegar las líneas de un archivo .env. Los secretos aparecen como `<unchanged>` y conservan su valor, una línea borrada elimina su variable salvo que la aplicación la necesite, y las variables opcionales de la receta aparecen comentadas con su ejemplo.
- **Variables con acentos** ([#790](https://github.com/MacRimi/ProxMenux/issues/790)): una aplicación cuyas variables tienen acentos u otros caracteres no ASCII se puede modificar y actualizar de nuevo; su configuración se lee igual en UTF-8 que en el Latin-1 que escribe Proxmox, y Modificar guarda los valores en UTF-8, como los espera la aplicación.
- **Los directorios del host en ZFS se pueden compartir con una aplicación**: cuando la instalación da a una aplicación acceso a un directorio del host con ACL, y el directorio está en un dataset ZFS sin soporte de ACL, activa ese soporte (`acltype=posixacl`, `xattr=sa`) en el dataset y en los montados dentro del directorio, y lo indica antes de preguntar. Los permisos de los archivos que ya hay se mantienen.
- **Los directorios del host se comprueban en la instalación y en Modificar**: un directorio que no existe solo se crea tras preguntar, y uno situado bajo un punto de montaje declarado que no está montado se rechaza. Un directorio que ya monta otro contenedor solo se comparte tras una confirmación, y se indica uno existente en el que la aplicación no puede escribir. Un directorio que ya contiene datos viene con un aviso de que las nuevas contraseñas o claves generadas pueden no abrirlos. Las revisiones de una aplicación multicontenedor enumeran los directorios del host que sus backups no restauran.
- **Una red privada desde Modificar**: Modificar añade, cambia o elimina un segundo dispositivo de red en un bridge existente o en una red privada nueva que ProxMenux crea y elimina con su último contenedor. El dispositivo siempre está gestionado por el host, así que Proxmox le da su dirección, y a un dispositivo añadido en Proxmox sin esa opción se le ofrece una corrección y se muestra en el Monitor.
- **Se conserva cada dispositivo de red**: los dispositivos añadidos en Proxmox más allá de los dos primeros (net2, net3…) se mantienen exactamente como están configurados en Actualizar, Modificar, Recrear, la recuperación y las actualizaciones de pilas, igual que se conserva net1.
- **Las aplicaciones con DHCP tienen su dirección al arrancar**: Proxmox pide la dirección DHCP de un contenedor de aplicación solo cuando la aplicación ya está en marcha, así que una que escucha en su propia dirección o la lee al arrancar (AdGuard Home con su dirección definida, Grafana Pyroscope) se detenía antes de tenerla. ProxMenux pide ahora la dirección primero, en la red del contenedor y antes de que arranque la aplicación, para las interfaces configuradas con DHCP en ese arranque; Proxmox mantiene la concesión como antes. Los contenedores con dirección fija no se tocan, y un contenedor movido a un nodo sin ProxMenux arranca como hasta ahora.
- **Las aplicaciones que necesitan una dirección estática la piden**: una aplicación multicontenedor que escribe su dirección pública al instalarse, como Penpot, va directamente a la dirección IPv4 estática y explica por qué, en lugar de ofrecer DHCP y detener después la instalación.
- **Se instalan y actualizan las imágenes que Proxmox no sabe identificar** ([#783](https://github.com/MacRimi/ProxMenux/issues/783)): una imagen cuyo sistema no reconoce Proxmox, como las Docker Hardened Images que usa ahora n8n (`ID=dhi`), se crea como contenedor no gestionado, con sus archivos de DNS y hosts preparados por ProxMenux, en lugar de detenerse con "unable to detect OS distribution".
- **Los módulos del kernel del host vuelven tras un reinicio**: una aplicación que necesita módulos del kernel en el host Proxmox, como WireGuard, los carga de nuevo cada vez que arranca su contenedor, así que sigue funcionando después de reiniciar el host. No se añade nada a la configuración del host.
- **El servidor multimedia de la suite Arr se actualiza**: Jellyfin, Plex y Emby instalados con la suite Arr montan un único `/data` compartido en lugar de sus propias rutas multimedia, y su actualización ya no se detiene con *Las rutas persistentes necesarias no se pueden eliminar*. Una ruta persistente que el contenedor tiene montada sigue sin poder quitarse.
- **Las aplicaciones instaladas con la 1.2.7 se actualizan con los datos guardados en su disco raíz**: cuando una imagen guarda datos en una ruta que la instalación dejó en el propio disco del contenedor (Tor, Whoogle, Kanboard, BIND9 o Chrony instalados con la 1.2.7), la actualización lleva ese contenido al nuevo contenedor antes de su primer arranque, como conserva Docker los volúmenes de un contenedor que recrea, en lugar de negarse con «La imagen declara rutas de datos que todavía están guardadas en el rootfs».
- **Las aplicaciones instaladas con la 1.2.8 vuelven a actualizarse** ([#758](https://github.com/MacRimi/ProxMenux/issues/758), reportado por [@makgiber1984](https://github.com/makgiber1984)): un directorio del host guardado con una barra final se lee como el mismo directorio en lugar de rechazarse como ruta no válida, y un volumen de la imagen que la instalación ofreció dejar fuera, como `/transcode` de Plex, ya no bloquea la actualización cuando se dejó fuera.
- **Se indican los volúmenes llenos** ([#769](https://github.com/MacRimi/ProxMenux/issues/769)): antes de una actualización se indica cualquier volumen de la aplicación lleno por encima del 90 %, y cuando un contenedor se detiene o falla su comprobación al arrancar, el error indica los volúmenes llenos de la aplicación, como un disco de base de datos que se llena mientras Immich reconstruye sus índices.
- **Se pueden actualizar los contenedores con replicación de almacenamiento**: el trabajo de replicación, que impedía a Proxmox sustituir el contenedor, se elimina con sus copias en el destino antes de reconstruir el contenedor, y se vuelve a crear con los mismos ajustes cuando termina la actualización o su recuperación; su primera sincronización copia el contenedor entero. Un nodo de destino apagado detiene la actualización antes de tocar nada.
- **PostgreSQL se mantiene en la versión mayor de sus datos**: cuando una imagen que sigue `latest` pasa a la siguiente versión mayor de PostgreSQL (como hizo `postgres:latest` de la 18 a la 19), la actualización toma la etiqueta de la versión que tienen los datos (`postgres:18`) en lugar de rechazarse, así que aplicaciones como Blinko siguen actualizándose. El Monitor y el menú anuncian una actualización de una imagen así solo cuando esa versión tiene una nueva publicación.
- **Los datos de PostgreSQL nunca se mueven a otra versión mayor**: cuando la imagen de una actualización movería los datos a otra versión mayor de PostgreSQL, el Monitor indica que hay que migrar los datos y no ofrece la actualización. Cuando no se puede leer la etiqueta de la versión de los datos, la actualización se vuelve a intentar más tarde.
- **Las actualizaciones de pilas comprueban el miembro web donde está ahora**: la comprobación de disponibilidad del servicio web de una pila pregunta a la dirección LAN que tiene el contenedor en ese momento, en lugar de la que tenía al instalarse la pila. Un miembro que el DHCP movió a otra dirección ya no hace fallar la actualización ni deshace toda la pila.
- **Las actualizaciones multicontenedor protegen a cada miembro**: ningún miembro arranca con el host mientras se sustituyen los miembros, así que una recuperación no pierde lo que ha escrito. Un miembro que estaba detenido antes de la actualización solo tiene que mantenerse en marcha y se vuelve a detener después. El arranque de la aplicación comprueba cada dependencia desde dentro de la propia red de la dependencia. Un Modificar de un miembro que falla a mitad se deshace, o indica lo que queda por revisar en Proxmox.
- **Las aplicaciones multicontenedor arrancan en más situaciones**: los miembros arrancan con snapshots de Proxmox o cambios pendientes, en hosts cuyo nombre incluye un dominio y en nodos sin ProxMenux. Una tarea puntual se comprueba antes de crear, detener o sustituir ningún contenedor.
- **Las actualizaciones comprueban la aplicación tal como responde ahora**: antes de detener una aplicación, ProxMenux le pregunta cómo responde, desde dentro de su propia red, y comprueba la nueva versión de la misma forma. Una aplicación configurada de forma distinta a su receta, como OpenCloud sirviendo HTTP sin cifrar detrás de un proxy inverso, un puerto cambiado con una variable o una respuesta que necesita iniciar sesión, se actualiza sin deshacerse. La recuperación, Modificar y las pilas terminan con un aviso en lugar de quedarse a medias cuando la aplicación restaurada no responde.
- **Las comprobaciones de arranque terminan en su tiempo límite**: la espera a que responda una aplicación, y las esperas de disponibilidad de las pilas, siguen al reloj, así que una comprobación de 240 s dura 240 s por despacio que la aplicación rechace cada petición.
- **Las snapshots de Proxmox ya no bloquean una actualización**: el menú y el Monitor enumeran las snapshots que puede eliminar un Actualizar o un Modificar, con sus fechas, y solo las eliminan cuando das tu conformidad, después del backup de la propia operación. Las actualizaciones programadas omiten la aplicación con su propio motivo y una notificación, y nunca eliminan una snapshot.
- **Las actualizaciones programadas se ejecutan una tras otra y explican por qué**: las actualizaciones del mismo minuto esperan su turno, hasta cuatro horas, y una imagen ya actualizada se registra como omitida sin notificación. Cada resultado indica su motivo, una restauración se notifica solo cuando ha ocurrido, y el retraso de publicación cuenta desde que ProxMenux vio una imagen por primera vez e instala exactamente la imagen que comprobó.
- **Las comprobaciones de actualizaciones ven más**: una cuenta de registro privado se usa en cuanto se guarda, una pila muestra una actualización cuando cambia cualquiera de sus imágenes, y una imagen instalada que el registro ya no sirve se sigue comparando. Una imagen rechazada, una etiqueta eliminada y una arquitectura que falta tienen cada una su propio mensaje, el resumen diario incluye las apps cuya imagen no indica versión, los cambios del catálogo llegan a las apps instaladas y un salto de versión mayor de PostgreSQL se comprueba en cada imagen nueva.
- **Comprobar de nuevo una instalación conservada tras su comprobación de arranque**: una aplicación que seguía arrancando cuando se agotó su comprobación conserva su contenedor, y *Comprobar de nuevo* en el menú o en el Monitor termina la instalación como una normal en cuanto responde.
- **Las confirmaciones de actualización nombran la aplicación** ([#829](https://github.com/MacRimi/ProxMenux/issues/829), [PR #830](https://github.com/MacRimi/ProxMenux/pull/830), aportado por [@WRCAs](https://github.com/WRCAs)): el menú pregunta «Actualizar OCI - qbittorrent» o «Actualizar la pila OCI - Karakeep» en lugar de un título genérico, así que cada pregunta de una actualización por lotes dice de qué aplicación se trata.
- **Mensajes de actualización más claros**: se indica la ruta necesaria rechazada, las opciones de montaje adoptadas y las líneas `lxc.*` sin procesar aparecen en el resumen de cambios tomados de Proxmox, la indicación para un comando de inicio que falta muestra el comando propio de la imagen, y una línea de usuario de inicio borrada en Proxmox hace que la aplicación vuelva a seguir su receta. Los datos que una imagen guarda en el disco raíz se llevan al nuevo contenedor, y un montaje que los ocultaría se rechaza.
- **Mensajes más claros**: los errores de las cuentas de registros indican la causa real en todos los idiomas, una regla de cortafuegos desactivada o restringida ya no cuenta como permitir el monitor del host, una ejecución de prueba ya no carga módulos del kernel, y los textos traducidos del catálogo llegan con la actualización del catálogo.
- **Los enlaces del Monitor siguen el puerto de la aplicación**: la dirección web de una aplicación OCI en el Monitor usa el puerto definido en sus variables en lugar del predeterminado de la receta.
- **El contenedor principal de una pila se comprueba en la ruta que declara su receta**, como una interfaz servida en /admin/, y la instalación muestra esa dirección.
- **Las aplicaciones que ignoran la señal de parada se detienen con Proxmox**: algunas aplicaciones tienen un primer proceso que descarta la petición de parada de Proxmox, algo que Docker oculta matándolas a los diez segundos. Ahora arrancan detrás de un init mínimo que transmite la petición, así que *Apagar*, un reinicio del host y los backups en modo parada las detienen limpiamente. La necesidad se lee del contenedor en marcha durante la instalación y en cada actualización. Hasta su próxima actualización, una aplicación instalada antes indica que se detenga con *Detener*.
- **Un arranque fallido muestra el registro de s6-overlay**: cuando no arranca una imagen que escribe su salida en el registro de s6-overlay, el registro de la operación y el error muestran sus últimas líneas. Se leen dentro del contenedor sin seguir enlaces.
- **Las actualizaciones desde un terminal arrancan el nuevo contenedor**: una actualización ejecutada desde el menú OCI ya no se detiene con *got no worker upid* al arrancar el nuevo contenedor.
- **Los problemas de red se detectan antes de detener la aplicación**: el bridge, su dirección y la red del monitor del host que necesita una actualización se comprueban primero, así que una actualización que no ha podido crear el nuevo contenedor deja intacto el que está en marcha.
- **Los VMID y las respuestas se comprueban antes de la descarga**: un VMID vacío toma el primer ID libre de todo el clúster, un VMID en uso en cualquier lugar se rechaza en el asistente y se vuelve a comprobar antes de crear el contenedor, y el nombre de host, los recursos y los directorios del host se comprueban justo después de cada respuesta. Una instalación predeterminada usa el adaptador serie que tiene el host, o continúa sin uno opcional.
- **Las imágenes descargadas se quedan con su aplicación**: una reinstalación sin conexión usa solo un archivo de la misma imagen, comprobado por su digest. Eliminar la imagen descargada de una instalación eliminada nunca se lleva una imagen que otro contenedor sigue usando. Antes de que una actualización descargue nada, comprueba que el backup cabe junto con los datos que lleva desde el disco raíz.
- **Las actualizaciones de ProxMenux esperan a las operaciones OCI**: el motor OCI se sustituye de una sola vez mientras no hay ninguna operación OCI en marcha; cuando hay una en curso, se conserva el motor actual y la actualización pide que se ejecute de nuevo.

## 🛟 OCI manager Apps — recuperación y seguridad

- **Una recuperación fallida devuelve sus datos a la aplicación**: antes de mover ningún disco, la recuperación de una actualización interrumpida comprueba que el backup se puede restaurar (almacenamientos disponibles, espacio libre, protección). Si Proxmox aun así rechaza la restauración, el contenedor recupera sus volúmenes de datos, directorios del host y discos desconectados tal como estaban, y la recuperación se puede ejecutar de nuevo, en lugar de dejar los datos en el contenedor temporal y la aplicación vacía.
- **Recuperar una sustitución de imagen interrumpida lo comprueba todo antes de detener nada** ([PR #793](https://github.com/MacRimi/ProxMenux/pull/793), aportado por [@jcastro](https://github.com/jcastro)): el registro sigue bloqueado mientras se instala el nuevo contenedor, y la recuperación comprueba el contenedor temporal, sus discos y sus montajes antes de apagar nada; cuando no puede continuar, se conservan el registro pendiente y su backup verificado.
- **Un contenedor restaurado solo se registra con sus datos**: el registro de aplicaciones OCI restauradas desde un backup ya no registra un contenedor al que le faltan sus volúmenes de datos, como tras una actualización interrumpida. El menú y el Monitor explican qué volúmenes faltan y qué contenedor temporal los contiene, y no se cambia nada.
- **Recuperar una operación interrumpida también sigue al contenedor**: cuando el contenedor restaurado se cambió en Proxmox antes de terminar la recuperación (sus discos movidos a otro almacenamiento, sus variables mostradas en el nuevo formato tras una actualización de Proxmox), la recuperación incorpora esos cambios al registro de la misma forma y termina, en lugar de detenerse con "The configuration changed after the backup was restored". Un cambio que no se puede conservar con seguridad sigue deteniéndola, y ahora indica cuál.
- **Una recuperación que devolvió la instalación anterior se completa aunque la aplicación no responda**: el contenedor se restaura desde su backup verificado tal como estaba antes de la operación, así que la recuperación se confirma con un aviso en lugar de quedarse pendiente, lo que bloqueaba cualquier actualización o cambio posterior.
- **Una recuperación de pila que restauró todos los contenedores puede conservar su estado actual** ([#769](https://github.com/MacRimi/ProxMenux/issues/769)): cuando la recuperación no puede arrancar la aplicación y después se cambia un contenedor en Proxmox, como un disco de base de datos ampliado para hacer sitio, recuperarla de nuevo desde el menú ofrece cerrar la operación conservando cómo está ahora cada contenedor. Un contenedor que la recuperación ya restauró nunca se vuelve a restaurar desde su backup, así que se conserva lo que se escribió o cambió en él después.
- **Una aplicación recuperada vuelve a poder escribir en sus volúmenes, sea cual sea su receta**: después de restaurar el backup de una actualización fallida, cada volumen gestionado recupera el propietario y los permisos que registró el backup. Hasta ahora solo los recuperaban los volúmenes que prepara una receta, así que una aplicación como n8n, que se ejecuta con su propio usuario, se detenía justo después de su recuperación.
- **La recuperación devuelve cada disco a su propio almacenamiento**: cuando una actualización falla, los discos restaurados vuelven al almacenamiento en el que estaba cada uno, y una actualización comprueba primero que hay espacio para restaurar su backup.
- **Las actualizaciones fallidas terminan antes y siempre se cierran**: cuando la nueva versión se detiene al arrancar, la actualización lo notifica al instante en lugar de esperar todo el tiempo de comprobación. Si el contenedor restaurado tampoco puede arrancar, la recuperación termina igualmente con un aviso que da el motivo, en lugar de quedarse pendiente. El cortafuegos del contenedor vuelve a estar activo antes del primer arranque del nuevo contenedor.
- **Conservar una pila recuperada conserva lo que se cambió en Proxmox** ([PR #809](https://github.com/MacRimi/ProxMenux/pull/809), aportado por [@jcastro](https://github.com/jcastro)): cuando *conservar el estado actual* cierra una recuperación de pila, cada contenedor conserva los discos, la memoria, los núcleos, las variables y los montajes que tiene ahora, de la misma forma que los adopta Gestionar; también se ofrece mientras la recuperación sigue en marcha, y solo se arrancan los contenedores que estaban en marcha antes.
- **Conservar una pila recuperada conserva sus permisos reparados** ([PR #803](https://github.com/MacRimi/ProxMenux/pull/803), aportado por [@jcastro](https://github.com/jcastro)): cuando se elige *conservar el estado actual* en una pila recuperada antes, los miembros ya restaurados conservan los permisos de volumen reparados desde entonces, y se rechaza un miembro sin prueba de su recuperación.
- **Recuperación tras un corte de luz**: un bloqueo de Proxmox dejado por una operación interrumpida a medias se libera en cuanto nada lo mantiene, un contenedor cuya creación se cortó se elimina y se restaura el backup, y el error indica los ajustes cambiados o el bloqueo que informa Proxmox. Una pila cambiada en Proxmox mientras su actualización aún se preparaba se cierra sin tocar ningún contenedor y conserva el cambio.
- **Recuperación sobre un contenedor creado antes de Proxmox VE 9.3**: una actualización que falla en un contenedor creado antes de Proxmox VE 9.3, que no tenía identidad de contenedor, vuelve a restaurar la instalación anterior. Una recuperación que se detuvo así se completa al elegir de nuevo *Recuperar la instalación anterior*.
- **Las operaciones interrumpidas nunca dejan una aplicación a medias**: Ctrl-C, un terminal cerrado o una conexión SSH perdida durante una instalación detienen la descarga y eliminan el contenedor creado a medias y sus archivos temporales antes de que salga el instalador. Las actualizaciones, Modificar, la recreación y la eliminación se ejecutan aparte del menú y del Monitor, así que una pestaña del navegador cerrada o un reinicio del Monitor no las cortan, y los restos de una ejecución interrumpida se limpian en la siguiente instalación.
- **Una instalación fallida deja el host como estaba**: los directorios del host que creó se eliminan mientras siguen vacíos, y se restauran las reglas de acceso y los ajustes de ZFS que cambió. Los pasos finales, como la regla de cortafuegos del monitor del host, solo avisan una vez que la aplicación funciona, y una aplicación que sigue arrancando cuando se agota su comprobación conserva su contenedor y se puede eliminar desde *Gestionar aplicaciones OCI instaladas*.
- **Una aplicación solo actúa sobre su propio contenedor**: las aplicaciones OCI y Secure Gateway reconocen su contenedor por la marca de sus Notas. Un contenedor que más tarde toma el VMID de uno eliminado nunca se arranca, detiene, actualiza, elimina ni reinicia por una reconexión USB, y una aplicación multicontenedor ya no arranca un contenedor que tomó el VMID de una de sus dependencias. Un contenedor que perdió la marca y se cambió en Proxmox se muestra pero no se toca: el mensaje da la marca para volver a pegarla, y el menú puede olvidar el registro sin tocar el contenedor.
- **La marca de identidad sobrevive a la edición de las Notas**: editar las Notas de un contenedor en el Monitor conserva la marca de su aplicación OCI. Un contenedor que la perdió se muestra como tal y la recupera con un clic cuando coinciden sus discos, su red y su imagen, y un clon o un backup restaurado junto al original se muestra como una copia y no se ofrece para recuperar.
- **Una aplicación eliminada libera lo que añadió al host**: cuando el contenedor de una aplicación OCI ya no existe, se liberan su regla de cortafuegos del host, su red privada y su hook de arranque, también cuando una nueva instalación toma su VMID. En un clúster, no se limpia nada mientras no se puede leer la lista de VMs y LXC.
- **Eliminar una aplicación comprueba primero cada contenedor**: un contenedor protegido o bloqueado detiene la eliminación antes de destruir nada, y el resumen enumera los discos no usados que se van con los contenedores. Para un miembro cambiado en Proxmox, el menú pregunta si eliminarlo con la aplicación o conservarlo como está. Solo se libera la red privada que creó ProxMenux, y un contenedor cuyo contenedor principal ya no existe se puede seguir eliminando por separado.
- **Una aplicación eliminada no deja copia del registro**: eliminar una aplicación OCI justo después de una actualización, o la última aplicación de un contenedor en la pestaña *App*, también borra sus copias dentro del contenedor y en el clúster, para que no vuelva a aparecer.
- **Las operaciones OCI se reservan los controles de encendido**: mientras una actualización, una recreación o una recuperación trabaja sobre un contenedor, o uno espera su recuperación, *Iniciar*, *Apagar*, *Reiniciar* y *Detener* en el Monitor están desactivados y explican por qué. Una actualización programada omite una aplicación con una operación interrumpida e indica que hay que recuperarla. Una operación que se interrumpió los retiene solo hasta su recuperación.
- **Aplicaciones migradas, restauradas y gestionadas por HA**: se guarda un perfil seccomp relajado en /etc/pve/proxmenux, así que la aplicación arranca en cualquier nodo, y las instalaciones anteriores se trasladan allí. Cada operación escribe la copia del registro en el nuevo contenedor antes de terminar, una aplicación recuperada con vigilancia recibe el servicio de vigilancia en su nodo, y Modificar o eliminar un contenedor gestionado por HA se detiene antes de cualquier cambio y explica cómo continuar.
- **Aplicaciones con snapshots de Proxmox**: hacer una snapshot ya no se toma como un cambio manual.
- **La vigilancia y otras operaciones**: un reinicio multicontenedor da tiempo a que arranque cada dependencia, la vigilancia nunca retiene una actualización, una eliminación o una instalación, y una aplicación que falla durante una instalación se reinicia al momento. Un fallo durante un backup en modo snapshot o suspensión se reinicia cuando termina el backup, y se respeta un rollback de snapshot que detiene un contenedor.
- **Desinstalar ProxMenux conserva las aplicaciones OCI**: la desinstalación se niega mientras una actualización o una recuperación de una aplicación OCI está a medias y, si no, conserva los registros de las aplicaciones OCI con sus backups, así que al reinstalar ProxMenux las vuelve a encontrar.

## 🧭 Catálogo OCI — aplicaciones nuevas

- **PrivateBin, MovieClaw, Penpot y Documenso llegan al catálogo** ([PR #787](https://github.com/MacRimi/ProxMenux/pull/787), [#786](https://github.com/MacRimi/ProxMenux/pull/786), [#789](https://github.com/MacRimi/ProxMenux/pull/789) y [#788](https://github.com/MacRimi/ProxMenux/pull/788), aportado por [@jcastro](https://github.com/jcastro)): PrivateBin comparte texto cifrado en el navegador mediante enlaces que pueden caducar; MovieClaw es un servidor multimedia que gestiona la reproducción, las descargas automáticas, los subtítulos y las peticiones en un solo contenedor, gratuito para uso personal; Penpot es una plataforma de diseño y prototipado para equipos; Documenso firma documentos electrónicamente y pide su servidor SMTP en la instalación predeterminada.
- **Internxt WebDAV llega al catálogo** ([PR #794](https://github.com/MacRimi/ProxMenux/pull/794), aportado por [@jcastro](https://github.com/jcastro)): la imagen oficial de Internxt sirve tu Internxt Drive por WebDAV con HTTPS. La instalación pide la cuenta y genera una contraseña aparte para los clientes WebDAV.
- **MT3K PPTP Client llega al catálogo** ([PR #549](https://github.com/MacRimi/ProxMenux/pull/549), aportado por [@MondoBoricua](https://github.com/MondoBoricua)): se conecta al servidor PPTP antiguo de un router doméstico y enruta por él las redes que indiques, y puede actuar como puerta de enlace para la LAN. Su ficha avisa de que PPTP es criptografía rota, solo para redes de confianza.
- **Unsloth**: Unsloth Studio y JupyterLab con los notebooks de Unsloth, para chatear con LLM y ajustarlos. Usa una GPU NVIDIA con CUDA, Turing (RTX 20) o posterior, o una GPU AMD compatible con ROCm, y funciona en la CPU para chatear con modelos GGUF cuando el host no tiene ninguna de las dos. Las dos interfaces web reciben una contraseña generada en la instalación. Es la misma aplicación que la entrada de Community Scripts, mostrada una sola vez en el catálogo.
- **Firefly III**: el gestor de finanzas personales se instala como tres contenedores: la aplicación, MariaDB y la llamada cron diaria que necesita, con sus claves generadas en la instalación.
- **openNutrition**: el registro de alimentación, suplementos y peso corporal del proyecto openGym se instala con su base de datos PostgreSQL.
- **Yamtrack**: el registro de películas, series, anime, juegos y libros se instala con Redis.
- **May**: gestor de vehículos para registros de repostajes y cargas, gastos, mantenimiento y recordatorios.
- **MusicGrabber**: busca una canción concreta en varias fuentes y la archiva, etiquetada, en una biblioteca de música existente.
- **Subsyncarr**: sincroniza los subtítulos de las carpetas multimedia con el audio usando ffsubsync, autosubsync y alass.
- **Strata**: ejecuta grandes modelos de lenguaje de tipo mixture-of-experts en una sola GPU NVIDIA o AMD, con un chat web y APIs compatibles con OpenAI y Anthropic; el instalador elige la imagen para la GPU del host.
- **Halogen Flash Server**: servidor de inferencia de LLM para la GPU integrada de los procesadores AMD Ryzen AI Max (Strix Halo).
- **openGym**: el registro de gimnasio y peso corporal de código abierto se instala como dos contenedores, la API con su volumen de datos y la interfaz web en el puerto 8080. La instalación pide la dirección que usa el navegador, y el primer perfil creado pasa a ser el administrador.
- **Joulenap llega al catálogo**: despierta con Wake-on-LAN los Proxmox Backup Server que permanecen apagados, ejecuta los backups de Proxmox VE a través de su API y los vuelve a apagar por SSH. El paquete sale desde la propia dirección del contenedor en la LAN.
- **Calibre-Web NextGen llega al catálogo**: la continuación comunitaria de Calibre-Web Automated, con importación automática de los libros que se dejan en su carpeta de entrada, sincronización con Kobo y KOReader y OPDS. La biblioteca y la carpeta de entrada van en un volumen del contenedor o en un directorio del host.
- **Selkies Desktop llega al catálogo**: la imagen de escritorio oficial del proyecto Selkies, un escritorio Ubuntu LXQt en el navegador. Como los demás escritorios Selkies, se abre sin contraseña, solo la pide en la instalación avanzada, copia y pega imágenes, y ofrece una GPU Intel/AMD o NVIDIA durante la instalación.
- **Caddy con módulos DNS llega al catálogo** (sugerido por [@adlpharm](https://github.com/adlpharm)): cinco compilaciones de serfriz/caddy-custom-builds junto al Caddy oficial, con los módulos Cloudflare, Cloudflare DDNS, DuckDNS, Porkbun y Cloudflare + CrowdSec, para certificados mediante el desafío DNS.
- **OpenTodo llega al catálogo** (sugerido por [@martin-hache](https://github.com/martin-hache)): el gestor de tareas local-first que funciona sin conexión, con proyectos compartidos. El token de configuración que se muestra al final de la instalación protege la creación de la cuenta del propietario.
- **nextDash llega al catálogo** (sugerido por [@martin-hache](https://github.com/martin-hache)): una página de inicio de marcadores manejada con el teclado, con widgets y comprobación del estado de los enlaces, sin acceso al socket de Docker.
- **Wealthfolio llega al catálogo** (sugerido por [@pdafoto](https://github.com/pdafoto)): el registro privado de inversiones para cuentas, posiciones y rendimiento de la cartera. La instalación crea su contraseña de acceso, la muestra al final y solo entrega a la app su hash Argon2id.
- **Homelable llega al catálogo** (sugerido por [@pdafoto](https://github.com/pdafoto)): mapea, documenta y vigila el homelab con escaneos de red, lienzos de topología y estado en directo. Su backend está en la LAN para que los escaneos encuentren también las direcciones MAC.
- **SiteWatcher llega al catálogo** (sugerido por [@NikKurkov](https://github.com/NikKurkov)): comprueba sitios web, sus certificados y sus dominios, y avisa por correo electrónico o Telegram. La web y el worker funcionan juntos en un contenedor, con la cuenta del propietario creada en la instalación.
- **CUPS Print Server en el catálogo** (solicitado en Telegram): comparte impresoras en la red con los drivers de Debian y las anuncia con Bonjour. La instalación crea la contraseña del usuario admin y la conserva en las actualizaciones.
- **Headscale en el catálogo** (solicitado en Telegram): tu propio servidor de control de Tailscale, con Headplane para gestionar usuarios, máquinas y reglas de acceso. La instalación pide la dirección a la que llegan los clientes de Tailscale; Headplane se abre en el puerto 3000, en /admin, con una clave de API de Headscale.

## 🧭 Catálogo OCI — aplicaciones y sus fichas

- **Las aplicaciones que solo funcionan en una GPU lo dicen primero**: en un host sin una GPU compatible con la aplicación, como Strata o la imagen CUDA de Open WebUI, la instalación se detiene antes de su primera pregunta e indica las GPU que necesita. Un host que solo puede ejecutar una de sus imágenes de GPU instala esa sin un mensaje sobre volver a la CPU.
- **No se ofrecen las GPU NVIDIA demasiado antiguas para una imagen**: una aplicación cuya imagen necesita una generación de NVIDIA más reciente, como Unsloth (Turing o posterior), ya no ofrece su aceleración NVIDIA en una GPU más antigua; la instalación indica la GPU y lo que necesita la imagen antes de descargar nada, y la instala en la CPU.
- **Immich con aceleración por GPU vuelve a actualizarse**: un Immich instalado por ProxMenux con una GPU Intel o AMD para aprendizaje automático o vídeo ya no detiene su actualización con *La receta traducida cambió durante la preparación*. La primera actualización reconstruye los cuatro contenedores, incluidos PostgreSQL y Valkey aunque su imagen no cambie, y un Immich ya actualizado una vez con la 1.2.9 vuelve a actualizarse. Si una receta traducida cambia de verdad, el error indica el contenedor y los campos.
- **Ollama y llama.cpp vienen con la GPU del host elegida**: su instalación preselecciona NVIDIA (CUDA) cuando el host tiene una GPU NVIDIA y Vulkan en una GPU Intel o AMD, como la Radeon 680M, en lugar de la CPU. ROCm sigue disponible, y Modificar conserva la aceleración en uso.
- **Lemonade funciona en GPU Intel y AMD con Vulkan**: su instalación ofrece un perfil Vulkan, preseleccionado en GPU como la Radeon 680M, además de ROCm para las GPU AMD que admite, y Lemonade elige el backend Vulkan por su cuenta. Su ficha tiene una descripción más completa, consejos actualizados y capturas oficiales del proyecto Lemonade.
- **Open WebUI + Ollama pregunta por CPU o NVIDIA**: la instalación ofrece la GPU NVIDIA (CUDA) para su Ollama integrado, preseleccionada cuando el host tiene una, y los modelos se ejecutan en ella. En un host con una GPU AMD o Intel, que su imagen no puede usar, la instalación indica que se instalen Ollama y Open WebUI por separado para ella.
- **LM Studio se instala y ejecuta sus modelos en la GPU**: su contenedor recibe un disco de 32 GB, que necesita su imagen, y la instalación pregunta por la CPU, una GPU Intel o AMD (Vulkan) o una NVIDIA (CUDA), con la GPU del host preseleccionada.
- **Pocket ID 3**: el catálogo instala `latest-debian`, la imagen con shell, y pide la dirección en la que se abre Pocket ID, un nombre de dominio, ya que Pocket ID no acepta ahí una dirección IP. Se ejecuta como `1000:1000`, el usuario de la versión 2, con un nuevo volumen `/app/cache`. Una instalación de la versión 2 pasa a la versión 3 con sus datos desde *Modificar* → *Opciones del catálogo*.
- **Authentik se actualiza publicación a publicación**: una imagen cuyo proyecto publica una etiqueta por versión y ninguna etiqueta móvil puede ahora seguir sus publicaciones. Authentik avanza una rama de publicación cada vez, así que una instalación con varias ramas de retraso recibe varias actualizaciones seguidas. El Monitor, su notificación y el menú indican la versión, el servidor y el worker se actualizan juntos, y el catálogo instala Authentik 2026.11.0.
- **Hermes tiene diez minutos para su primer arranque** ([issue #815](https://github.com/MacRimi/ProxMenux/issues/815)): tras un cambio de imagen, Hermes prepara sus plugins antes de responder, así que las instalaciones y las actualizaciones esperan ahora hasta diez minutos. Las instalaciones existentes toman la espera más larga en su próxima actualización, y se conserva una comprobación de arranque cambiada por el usuario.
- **AnythingLLM conserva sus ajustes en las actualizaciones**: los proveedores, modelos y claves definidos en AnythingLLM están en su volumen de datos, así que una actualización o una recreación los conserva. Las instalaciones que los perdieron en una actualización anterior necesitan introducirlos de nuevo, o restaurarlos desde un backup hecho antes de esa actualización.
- **wallabag conserva sus artículos y usuarios en las actualizaciones**: su base de datos pasa del disco raíz a un nuevo volumen de datos de 4 GB en la próxima actualización, y se queda ahí a partir de entonces.
- **BookOrbit se puede actualizar**: la actualización ya no rechaza su pila con *La imagen declara rutas de datos que todavía están guardadas en el rootfs: /var/lib/postgresql*. Su base de datos guarda todos sus datos en `PGDATA`, en un volumen montado bajo la ruta que declaran las imágenes de PostgreSQL 18, y la actualización ahora lo reconoce, también en instalaciones hechas antes de esta versión. Se ha probado por completo: instalación, acceso web, reinicio, Modificar, actualización de la pila, y backup y restauración con sus datos.
- **Stirling PDF instalado con la 1.2.7 o la 1.2.8 vuelve a actualizarse** (reportado en Telegram): esas instalaciones seguían descargando la imagen a través de `docker.stirlingpdf.com`, un proxy cuya cuota compartida de Docker Hub está casi siempre agotada, así que la actualización fallaba con *The registry limited the requests*. Ahora usan la imagen oficial `ghcr.io/stirling-tools/stirling-pdf`, la misma, cuando se actualizan, cuando se comprueban sus actualizaciones o cuando toman las opciones del catálogo actual.
- **JDownloader en modo headless se actualiza**: con `JDOWNLOADER_HEADLESS=1` la imagen no sirve interfaz web en el puerto 5800, y la actualización ya no la espera hasta agotar el tiempo: comprueba que el contenedor sigue en marcha. La comprobación web vuelve si se elimina la variable.
- **Webtop pregunta qué escritorio instalar**: la instalación predeterminada y la avanzada ofrecen todos los escritorios que LinuxServer publica para Webtop (Selkies sobre Ubuntu, el predeterminado, y XFCE, KDE Plasma, MATE, i3 y LXQt sobre Alpine, Arch, Debian, Fedora y Ubuntu), y las actualizaciones conservan el elegido. Webtop también pregunta por la GPU en la instalación predeterminada, y solo ofrece los perfiles que admite cada escritorio.
- **Grafana Pyroscope guarda sus datos en su propio disco**: la receta monta ahora `/data`, donde Pyroscope guarda sus perfiles, en lugar de una ruta que no usa. Las instalaciones existentes conservan el contenido de `/data` en cada actualización.
- **NUT Server se instala con la imagen actual**: la configuración escrita para cada SAI toma el grupo que la imagen da a su carpeta, así que `upsd`, que la imagen ejecuta ahora con el usuario `nut`, puede leerla ([#762](https://github.com/MacRimi/ProxMenux/issues/762)).
- **Secure Gateway también reenvía IPv6** (reportado en Telegram): la puerta de enlace activa el reenvío IPv4 e IPv6 dentro de su propio contenedor en cada arranque, así que funcionan un nodo de salida o una ruta IPv6, y conserva la dirección y la ruta IPv6 que le da la LAN. Ya no se escribe nada en el host. Las puertas de enlace instaladas con versiones anteriores lo reciben al iniciarse, reiniciarse o actualizarse desde el Monitor.
- **Secure Gateway no deja nada atrás cuando falla**: una clave de autenticación rechazada, una puerta de enlace que no llega al servidor de control de Tailscale, un arranque fallido o unos ajustes que no se pueden escribir eliminan el nuevo contenedor y explican por qué, también cuando una clave de un solo uso ya se ha gastado. Un tailnet que aprueba los dispositivos nuevos recibe un aviso para aprobar la máquina. Una nueva clave de autenticación conserva todos los ajustes de Tailscale y devuelve el inicio de sesión anterior si la clave se rechaza. Un contenedor de puerta de enlace cuyo nombre de host o ajustes se cambiaron espera a *Confirmar que es la puerta de enlace* antes de cualquier acción.
- **Vaultwarden enlaza solo a su proyecto**: su ficha ya no presenta un sitio gestionado por la comunidad como su web oficial; el proyecto no tiene ninguna, y se mantiene el enlace a su código fuente.
- **OpenCloud muestra capturas en su ficha**: cuatro imágenes oficiales de los repositorios de OpenCloud, cada una citando su fuente.

- **Capturas e iconos de las fichas del catálogo**: Pocket ID, SABnzbd, OctoPrint, ProjectSend, ente Photos, Metabase, Flowise, Baserow, Gameyfin y Miniflux vuelven a mostrar sus capturas, y SickChill su icono, desde donde los publica ahora cada proyecto.
- **Los logotipos negros se ven en el tema oscuro**: los logotipos de Documenso, netboot.xyz y NextDash, una marca negra sobre fondo transparente, se dibujan en claro en el tema oscuro del Monitor, y el logotipo de Notara vuelve a verse desde la nueva ruta de su repositorio. Una actualización del catálogo da al momento su versión oscura a los logotipos de las aplicaciones que añade, en lugar de tras diez minutos y una recarga de la página (visto en CUPS Print Server).
- **Firefly aparece como lo que es**: el servidor WireGuard de uusec pasa a Acceso remoto y VPN con su propio icono, así que ya no se confunde con Firefly III.

## 💻 Máquinas virtuales

- **Máquinas virtuales desde imágenes cloud oficiales**: «Crear VM con Linux» puede crear una máquina virtual, o una plantilla desde la que clonarlas, a partir de la imagen cloud de Debian, Ubuntu, Fedora, Rocky, AlmaLinux, openSUSE, Alpine o Arch. La imagen se comprueba con el checksum que publica su distribución, y cloud-init configura el usuario, la clave SSH o la contraseña (incluido el acceso SSH con contraseña, que las imágenes cloud traen desactivado), la red y el agente de QEMU en el primer arranque, así que la máquina está lista en un minuto sin instalador.
- **Máquinas virtuales desde imágenes cloud en el Monitor**: la página Máquinas virtuales y el Catálogo abren un asistente que crea la misma máquina o plantilla que el menú, con el mismo motor. Cada paso se ejecuta como una tarea nativa de Proxmox, con el progreso de la descarga y el registro de la tarea a la vista, y la operación continúa aunque se cierre la página.
- **Máquinas virtuales desde plantillas con cloud-init**: «Crear VM desde plantilla», en la pestaña Menux y en los menús de Linux y Windows, y el botón «Crear VM desde imagen cloud o plantilla» del Monitor, clonan una plantilla con unidad Cloud-Init y dan a la nueva máquina su nombre, usuario, contraseña o claves SSH, red y tamaño de disco, como tareas nativas de Proxmox.
- **Plantillas de Windows con Cloudbase-Init**: el menú de Windows tiene sus tres pasos en orden: «Preparar VM como plantilla», «Convertir VM preparada en plantilla» y «Crear VM desde plantilla». Cuando todavía no hay nada que convertir o clonar, el menú indica lo que falta y ofrece empezarlo, y el Monitor remite a la opción del menú para Windows y crea una plantilla de Linux desde una imagen cloud con un clic. Un disco de ProxMenux lleva un script que instala los drivers VirtIO, el agente de QEMU y Cloudbase-Init y ejecuta Sysprep; después la máquina detenida pasa a ser una plantilla desde el menú o el Monitor, y cada clon arranca con su propio nombre, contraseña de administrador y red. La idea viene de [thundervm/proxmox-windows-template](https://github.com/thundervm/proxmox-windows-template); ProxMenux usa el soporte de Cloudbase-Init que ya tiene Proxmox VE, sin cambiar archivos de Proxmox.
- **Menú de instalación de Windows alineado en todos los idiomas**: las columnas de sus opciones son tan anchas como su texto más largo, así que el encabezado queda sobre ellas, como en el menú de Linux.

## 💽 Discos y almacenamiento

- **Discos de arranque de Proxmox (ZFS) en el Administrador de discos**: sustituye un disco del pool raíz ZFS, uno averiado o uno por otro más grande, añade un espejo a un pool de un solo disco y amplía el pool tras poner discos más grandes. Copia las particiones de un disco sano y prepara la partición de arranque con proxmox-boot-tool, así que cualquier disco del pool puede arrancar el host, en UEFI y en BIOS. El Monitor muestra los discos de arranque en los detalles del pool raíz, con las mismas operaciones para los administradores; una operación sigue en marcha en el host aunque se cierre el navegador. La idea viene de los scripts de Proxmox de [kneutron](https://github.com/kneutron/ansitest).
- **Autopruebas SMART en discos SAS**: iniciar una autoprueba en un disco SAS/SCSI se notifica como iniciada (responden "Self Test has begun" en lugar de "Test will complete"), y una prueba en curso se encuentra en la primera fila de su registro de autopruebas, así que el menú la muestra en progreso y la prueba larga, en el menú y en el Monitor, espera a que termine antes de guardar su resultado ([#763](https://github.com/MacRimi/ProxMenux/issues/763)).
- **Los errores de una carcasa USB se quedan con la carcasa**: cada observación de un disco detrás de un puente USB registra el puente por el que llegó. Después de mover el disco a otra carcasa, las anteriores se enumeran aparte y ya no cuentan para el disco. Las observaciones registradas antes de este cambio se distinguen por el puente que nombra smartd en ellas, como `[USB NVMe JMicron]`.
- **El almacenamiento de Proxmox en filas compactas**: la página Almacenamiento enumera cada almacenamiento de Proxmox en una fila, con su tipo, barra de uso, espacio usado y total, espacio libre y estado, agrupados en almacenamiento de este nodo, almacenamiento compartido y de red, y servidores de backup, con el número de activos en el título.
- **Pools ZFS y montajes remotos en filas compactas**: en pantallas más anchas, cada pool y cada montaje NFS o CIFS ocupan una fila con las mismas columnas que la lista de almacenamiento de Proxmox, con su barra de uso, espacio usado y libre y estado, y debajo su disposición y su último scrub, o su origen; cada uno abre sus detalles. En un teléfono conservan sus propias tarjetas.
- **Capacidad total de los discos físicos**: la tarjeta Discos físicos muestra la capacidad bruta de todos los discos juntos.
- **Tendencia de temperatura en cada tarjeta de disco**: junto a la temperatura de un disco, un pequeño gráfico azul muestra sus últimas 24 horas, a partir del histórico que ya guarda el Monitor.
- **Qué contiene cada almacenamiento** (a partir del análisis de almacenamiento de [@jcastro](https://github.com/jcastro)): *Analizar espacio* abre una pestaña para cada almacenamiento de Proxmox del nodo, empezando por local, y una fila de la lista de almacenamiento abre su propia pestaña. Cada pestaña enumera, en solo lectura y desde el propio Proxmox, los discos, snapshots y backups de cada VM y LXC, con el espacio que ocupa de verdad un disco thin o ZFS junto al espacio asignado, y las imágenes ISO, las plantillas y el resto del contenido.
- **Análisis de almacenamiento bajo demanda** ([PR #805](https://github.com/MacRimi/ProxMenux/pull/805), aportado por [@jcastro](https://github.com/jcastro), [issue #760](https://github.com/MacRimi/ProxMenux/issues/760)): los administradores pueden pedir un desglose en solo lectura del espacio usado en el host, un LXC local en marcha o una VM Linux: directorios más grandes, archivos de APT, el journal y las rutas de Docker. Una VM se lee a través del agente de QEMU solo después de una segunda acción explícita, y nunca se borra nada.
- **Liberar espacio** ([PR #822](https://github.com/MacRimi/ProxMenux/pull/822) y [PR #823](https://github.com/MacRimi/ProxMenux/pull/823), aportado por [@jcastro](https://github.com/jcastro), [issue #760](https://github.com/MacRimi/ProxMenux/issues/760)): desde *Analizar espacio*, los administradores pueden limpiar la caché de APT, los journals archivados que empezaron hace más de 30 días, las imágenes de Docker sin etiqueta y la caché de compilación de Docker sin usar en el host, un LXC en marcha o una VM. Una vista previa muestra la estimación y qué categorías están disponibles, y no se ejecuta nada hasta confirmarlo; las imágenes etiquetadas, los volúmenes y los datos de las aplicaciones nunca se tocan. La estimación del journal cuenta solo los archivos que elimina systemd.
- **Pruebas SMART de SAS en curso y su historial** ([PR #798](https://github.com/MacRimi/ProxMenux/pull/798), aportado por [@jcastro](https://github.com/jcastro)): un disco SAS muestra la prueba que está en marcha con su progreso, y sus pruebas completadas, en lugar de inactivo.

## 🖥️ Monitor — hardware

- **Mapa de ranuras de memoria**: la sección Memoria de la página Hardware muestra la memoria instalada y cómo está formada, su tipo, velocidad y modo de canal, ECC, y la memoria instalada frente al máximo que admite la placa, indicando si crece con ranuras libres o con módulos más grandes; avisa cuando los módulos funcionan por debajo de su velocidad nominal. Un mapa dibuja cada ranura, ocupada o vacía, agrupadas por canal o por procesador; en servidores con varios procesadores indica si la memoria está repartida por igual entre ellos, y cada módulo muestra su ubicación, rango y número de pieza en una fila. En un host que no publica sus módulos, como una Raspberry Pi, la sección muestra solo la memoria instalada.
- **Voltaje de cada módulo de memoria**: los módulos de memoria de la página Hardware muestran el voltaje que el firmware ha fijado para cada uno.
- **Hosts con varios procesadores** ([#764](https://github.com/MacRimi/ProxMenux/issues/764)): la temperatura de CPU es la del procesador más caliente, así que el aviso de salud, el widget y su gráfica vigilan también el segundo; la tarjeta Temperatura enumera cada procesador (CPU 1, CPU 2). La sección térmica de la página Hardware muestra cada procesador en su propio bloque, con su paquete y sus núcleos en filas compactas y los límites alto y crítico del sensor, así que un servidor de dos procesadores ocupa una fracción del espacio que ocupaba. Sus barras y cifras se ponen amarillas desde 60 °C y rojas desde 75 °C, la misma escala que la tarjeta Temperatura y su gráfica.
- **La temperatura de CPU solo viene de la CPU**: un host sin el sensor de su CPU cargado ya no muestra otro sensor, como una tarjeta de red, como temperatura de CPU. La tarjeta muestra N/D y el módulo que hay que cargar (`k10temp` en AMD, `coretemp` en Intel), y el valor indica el sensor del que procede.
- **Carga de las GPU NVIDIA**: los detalles de una tarjeta NVIDIA muestran el uso de la GPU, su codificador y su decodificador mientras trabajan, como durante una transcodificación de Jellyfin o Plex, en lugar de barras vacías de motores de Intel.
- **Memoria compartida de la GPU**: los detalles de la GPU muestran, después de su propia memoria, la que comparte con el sistema. En AMD es el GTT, con total, usado y libre, donde está la mayor parte de lo que usa una Radeon integrada; en una GPU integrada de Intel, que no tiene un tamaño fijo, la memoria que ocupan sus procesos.
- **La potencia muestra solo valores medidos**: la página Hardware enumera cada lectura de potencia del host (la máquina completa desde IPMI o un medidor de potencia ACPI, la salida del SAI, la CPU desde RAPL, el SoC desde el PMIC y otros sensores de potencia), cada una con lo que abarca, e indica cuando ningún sensor mide la máquina completa. Una lectura de la máquina completa va primero, por delante de la CPU.

## 🖥️ Monitor — VMs y LXC

- **Cortafuegos de cada VM y LXC** ([PR #716](https://github.com/MacRimi/ProxMenux/pull/716), aportado por [@Vaso73](https://github.com/Vaso73), [discusión #301](https://github.com/MacRimi/ProxMenux/discussions/301)): la pestaña Cortafuegos de los detalles de una VM o un LXC crea y edita reglas con direcciones, puertos, macros de Proxmox, protocolos y tipos ICMP, alias, conjuntos de IP y grupos de seguridad, gestiona los alias y conjuntos de IP propios de la VM o el LXC, y configura DHCP, NDP, los anuncios de router y el filtrado de MAC e IP. El acceso de solo lectura no puede cambiarlo, y las cuentas de Proxmox necesitan sus permisos sobre esa VM o ese LXC.
- **Snapshots de VMs y LXC, con aviso de antigüedad** ([PR #802](https://github.com/MacRimi/ProxMenux/pull/802), aportado por [@jcastro](https://github.com/jcastro), [issue #751](https://github.com/MacRimi/ProxMenux/issues/751)): los detalles de una VM o un LXC enumeran sus snapshots con su fecha de creación, y un límite de antigüedad opcional en Umbrales del monitor de salud (desactivado por defecto) envía un aviso por cada snapshot más antigua que ese límite.
- **Una aplicación OCI se puede eliminar desde su contenedor en el Monitor**: *Eliminar* en un contenedor de OCI manager Apps ya no enumera sus volúmenes, directorios del host y ajustes del LXC como obstáculos. Ofrece *Eliminar con OCI manager Apps*, que abre la eliminación del menú en el terminal: muestra lo que se borra, pregunta antes y elimina los volúmenes y, en una aplicación multicontenedor, los demás contenedores. No hace falta detener el contenedor antes.
- **Cerrar un visor de actualización ya no rompe otras peticiones** ([PR #811](https://github.com/MacRimi/ProxMenux/pull/811), aportado por [@Vaso73](https://github.com/Vaso73)): cerrar la salida de una actualización de un LXC o del host termina su conexión limpiamente, así que la página VMs y LXC ya no recibe errores 502 en ese momento, y la actualización sigue en segundo plano.
- **Las etiquetas de acción de los LXC caben en tabletas** ([PR #795](https://github.com/MacRimi/ProxMenux/pull/795), aportado por [@Vaso73](https://github.com/Vaso73)): por debajo de 800 px, la barra de acciones de un LXC muestra sus iconos con un texto emergente, así que las etiquetas largas, como *Force stop* en eslovaco, ya no se cortan.
- **Terminales del Monitor en Chrome y Edge sin HTTPS** ([#782](https://github.com/MacRimi/ProxMenux/issues/782)): el Monitor servido por HTTP usa el mismo servidor que con HTTPS, así que un terminal, una ejecución del Catálogo o una vista de actualización terminan limpiamente en lugar de fallar con "Invalid frame header" y reconectarse.

## 🖥️ Monitor — aplicaciones LXC

- **Se detectan las actualizaciones de OmniRoute** ([PR #799](https://github.com/MacRimi/ProxMenux/pull/799), aportado por [@jcastro](https://github.com/jcastro), [discusión #306](https://github.com/MacRimi/ProxMenux/discussions/306)): una instalación global de OmniRoute con npm en un LXC se reconoce y se compara con la última publicación de npm.
- **El detector de prueba funciona con apps OCI** ([PR #818](https://github.com/MacRimi/ProxMenux/pull/818), aportado por [@Vaso73](https://github.com/Vaso73)): en el editor de app de un contenedor OCI, la prueba muestra la imagen instalada y la última, como hace la comprobación de actualizaciones habitual, desde cualquier registro, incluidas las recompilaciones de la misma versión.

## 🖥️ Monitor — salud, registros y actualizaciones

- **El aviso de temperatura sigue la temperatura de CPU que se ve en pantalla** ([#764](https://github.com/MacRimi/ProxMenux/issues/764), reportado por [@68vtm7s98c-ship-it](https://github.com/68vtm7s98c-ship-it)): la comprobación de salud lee el mismo sensor de CPU que el widget de temperatura y su historial, y solo avisa cuando todas las lecturas de los últimos tres minutos superan los 80 °C. Una tarjeta de red o una controladora que se calienta un momento ya no lo activa, y el aviso muestra la temperatura que lo provocó.
- **Una actualización de paquetes de Proxmox ya no marca todos los almacenamientos como no disponibles** ([#766](https://github.com/MacRimi/ProxMenux/issues/766), reportado por [@Joshua1264](https://github.com/Joshua1264)): cuando Proxmox informa del estado de un almacenamiento como desconocido, como hace con todos mientras se reinician pve-cluster o pvestatd, el Monitor pregunta al nodo antes de lanzar una alerta. Un almacenamiento caído se sigue notificando al momento; uno cuyo estado no se puede confirmar durante 15 minutos se notifica entonces, y una recuperación indica que el almacenamiento vuelve a estar disponible.
- **Sin falso «reinicio necesario» tras actualizar una rama de kernel anterior** ([#779](https://github.com/MacRimi/ProxMenux/issues/779), [PR #780](https://github.com/MacRimi/ProxMenux/pull/780), aportado por [@WRCAs](https://github.com/WRCAs)): en un host que ejecuta una rama de kernel más reciente, una marca de reinicio que solo nombra kernels no más recientes que el que está en marcha ya no mantiene el aviso; un kernel instalado más reciente, otro paquete o un cambio de ProxMenux siguen pidiendo el reinicio.
- **Se pueden listar las actualizaciones pendientes del host** ([discusión #53](https://github.com/MacRimi/ProxMenux/discussions/53)): en el Monitor, el número de paquetes de Información del sistema y *Ver paquetes* en las actualizaciones del monitor de salud abren la lista de lo que haría la actualización del host: cada paquete con la versión instalada y la nueva, los paquetes nuevos que instala (como un kernel nuevo) y las actualizaciones de seguridad marcadas, con un filtro. Los dos sitios cuentan ahora los mismos paquetes. Solo los muestra: el host se actualiza como antes.
- **La auditoría de salud ya no da por incompleto un canal de Telegram o de correo que funciona** ([#770](https://github.com/MacRimi/ProxMenux/issues/770), reportado por [@ajmasia](https://github.com/ajmasia)): un canal de Telegram sin tema y un canal de correo sin usuario o sin host SMTP cuentan como configurados, ya que esos campos son opcionales.
- **Ocultar entradas en Registros del sistema** ([#781](https://github.com/MacRimi/ProxMenux/issues/781), sugerido por [@V4ler1an](https://github.com/V4ler1an)): los textos añadidos bajo los filtros, o desde los detalles de una entrada, dejan fuera las entradas que los contienen, como un almacenamiento que está desconectado a propósito y llena el journal. `journalctl` los deja fuera en el host, así que la lista carga las entradas que quedan y los contadores no las cuentan; cada texto es una etiqueta que las devuelve al quitarla.
- **Los ajustes de seguridad vuelven a leer la 2FA**: la página Seguridad pregunta el estado de la cuenta con su sesión, así que una cuenta con verificación en dos pasos recibe el campo del código al crear un token de API o cambiar su contraseña, y la opción de desactivar la 2FA en lugar de activarla ([#761](https://github.com/MacRimi/ProxMenux/issues/761)).

## 🖥️ Monitor — pestaña Catálogo

- **Aplicaciones nuevas del catálogo OCI**: la entrada del catálogo de OCI manager Apps es ahora «Aplicaciones nuevas», con las añadidas desde la última visita, las añadidas en los últimos 30 días, de la más nueva a la más antigua, y la actualización del catálogo; la pestaña Catálogo del Monitor tiene un recuadro «Nuevas en los últimos 30 días». En una instalación estable, una aplicación cuenta como nueva desde el día en que la recibe el host, y una instalación o actualización cuenta las añadidas desde la última visita a partir del catálogo que trae ([#767](https://github.com/MacRimi/ProxMenux/issues/767)).
- **Los comandos de ayuda e información se abren al momento desde el Catálogo**: cada uno muestra un icono de lo que es, con la marca de ProxMenux junto a su nombre, y se abre en el terminal sin pasar por su ficha. Cualquier opción del menú puede indicar su icono de la misma forma: las opciones que crean una VM de NAS, Windows o Linux o un LXC desde una plantilla, y Fail2Ban y Lynis, muestran ahora el suyo.

## 🧩 Monitor — plugins

- **Apps de otros proyectos en una pestaña de su página**: una app de plugin instalada dentro del Monitor se abre en su propia pestaña de la página a la que pertenece, con *Volver* a la página de ProxMenux. El Monitor la sirve en su propia dirección, con la sesión y el rol del usuario en el Monitor y sin inicio de sesión propio, así que funciona igual por IP o a través de un proxy inverso, sin puertos adicionales.
- **Apps independientes**: una app que lo admite se puede instalar de forma independiente, elegido en la instalación, con su propia dirección e inicio de sesión y sin pestaña en el Monitor. ProxDnx es una app independiente.
- **EasyZFS dentro del Monitor** (con [@gnacho](https://github.com/gnacho)): EasyZFS se abre en una pestaña de la página Almacenamiento con la sesión y el rol del usuario en el Monitor, escuchando solo en el host, y se puede seguir instalando de forma independiente.
- **Plugins en el Catálogo**: Catálogo → Plugins de ProxMenux enumera los plugins oficiales, que vienen con ProxMenux (EasyZFS, ProxDnx y AOOSTAR LCD cards), con capturas y lo que pide cada uno. Los plugins para un hardware concreto muestran el hardware que necesitan y solo se instalan donde está presente. Instalar copia el plugin y ejecuta el instalador de su app en el terminal del Catálogo; las versiones nuevas se anuncian e instalan desde el mismo sitio, y desinstalar muestra lo que se elimina y siempre conserva los datos de la app. En Proxmox Backup Server la misma lista está en Administración → Plugins de ProxMenux.
- **Bloques de plugins**: un plugin puede añadir tarjetas a su página del Monitor, dibujadas por el Monitor a partir de lo que su recolector lee cada pocos minutos en una unidad aislada de solo lectura; AOOSTAR LCD cards añade a Hardware el estado de su servicio y de su panel.
- **Plugins que leen el Monitor**: un plugin como ProxDnx recibe un token de API propio de solo lectura, sea cual sea la cuenta que lo instale, que dura hasta que se desinstala el plugin.
- **Los plugins reciben su token del Monitor una vez activadas las cuentas**: un plugin que lee la API del Monitor y se instaló cuando el Monitor no tenía cuentas recibe su token de solo lectura en su siguiente instalación o actualización, en lugar de no recibirlo nunca.
- **EasyZFS en kernels sin ZFS**: en un kernel que no incluye ZFS, como el de Raspberry Pi OS, instalar EasyZFS compila primero el módulo ZFS con `zfs-dkms`, que DKMS vuelve a compilar en cada actualización del kernel.

## 🦾 Raspberry Pi y otras placas ARM

- **Memoria en la página Hardware**: una sección Memoria muestra la memoria instalada y la utilizable, su tipo, velocidad y corrección de errores cuando el sistema los publica, y las ranuras en uso, también en placas sin SMBIOS, que toman el tamaño del device tree. Los dispositivos ZRAM pasan aquí desde la tarjeta de memoria de General, con su ratio de compresión, el ahorro y, si está configurado, el dispositivo de writeback y lo que ha escrito.
- **eMMC y tarjetas SD como discos**: una eMMC o una tarjeta SD se muestra con su tipo, modelo y desgaste según la propia tarjeta (vida usada y bloques de reserva), sin errores de SMART en reposo. Las áreas de arranque del hardware de una eMMC, los lectores de tarjetas vacíos y las bahías USB vacías ya no aparecen como discos, y la capacidad total cuenta solo los discos reales.
- **Sensores, placa y red nombrados como en el hardware**: los sensores de PHY Ethernet llevan el nombre de su interfaz, la temperatura de CPU de los SoC ARM va en el grupo de CPU, los rótulos de bus como *ISA adapter* se ocultan solo en los dispositivos de device tree, la placa muestra su SoC, la CPU cuenta los núcleos de cada clúster, y se enumera un puerto Ethernet integrado que no está en PCI. La GPU del SoC aparece en la página Hardware con sus nodos `/dev/dri`.
- **Potencia y voltaje de alimentación**: la potencia del SoC medida en las líneas del PMIC aparece con el voltaje de entrada, y una alarma de voltaje de alimentación (subtensión o sobretensión) aparece en la página Hardware y en Salud, con una notificación.
- **Reinicio tras una actualización del kernel en kernels que no son de Proxmox**: un paquete de kernel actualizado o más reciente de la misma variante, como el kernel de Raspberry Pi, se detecta como reinicio pendiente.
- **Cortafuegos sin iptables legacy**: cuando el kernel no tiene el módulo `ip_tables` e iptables usa el backend legacy, la página Seguridad explica que las reglas se guardan pero no se aplican, y Salud muestra un solo aviso con la solución (pasar iptables a `iptables-nft` o usar el `proxmox-firewall` de nftables) en lugar de errores críticos, en cascada y persistentes.
- **Datos en directo de las GPU de SoC**: hacer clic en una GPU de SoC (V3D, Mali, Adreno…) en la página Hardware abre la ventana de la GPU con su carga por motor, frecuencia, temperatura del SoC, la memoria compartida en uso y los procesos que la usan, incluidos los de dentro de los contenedores. Los detalles de un LXC indican la GPU que recibe: Intel, AMD, NVIDIA o la GPU del SoC, como Broadcom V3D.
- **Solo lo que funciona en ARM en el Catálogo y los menús**: en un host ARM, las opciones de VM que crean máquinas x86 (NAS, Windows, macOS, Synology, ZimaOS, Linux desde ISO), el instalador del driver de NVIDIA y el passthrough PCI a VMs se ocultan en el Catálogo, en la búsqueda del menú y en los menús; las VMs desde imágenes cloud y plantillas se mantienen.
- **Las apps OCI usan la GPU del SoC**: la GPU de una placa ARM se detecta y se ofrece a todas las aplicaciones que pueden usarla. Los escritorios Selkies (Webtop y las demás apps de escritorio) dibujan el escritorio en ella mientras la CPU codifica el vídeo; las aplicaciones que necesitan VA-API, NVIDIA, ROCm o CUDA explican por qué no se ofrece la GPU de la placa.

## 🔔 Notificaciones

- **Las notificaciones de salud nombran el sistema de archivos completo**: un aviso dice "Host root filesystem (/) on rpool/ROOT/pve-1" con su espacio libre en lugar de "/", y las lecturas rutinarias que registra smartd ("Temperature_Celsius changed from 61 to 62") ya no pasan a la reescritura con IA como si fueran fallos.
- **Un servicio fallido es una sola notificación que explica por qué**: las líneas que escribe systemd por un fallo cuentan como un solo evento, nombrado por su servicio, y el mensaje añade lo que escribió el servicio antes de detenerse (para logrotate, "state file is already locked"). Un grupo de fallos enumera cada servicio con su motivo y ya no sugiere reiniciar el nodo.
- **Notificaciones agrupadas solo cuando hay un grupo**: el mismo evento que llega dos veces ya no cuenta como uno más, un único evento adicional llega con su propio mensaje en lugar de un resumen "+1 more", y los eventos demasiado pocos para agruparse ya no se pierden. Un grupo real enumera todos los eventos que contiene, sin la reescritura con IA, que dejaba líneas fuera de la lista.
- **Los avisos del clúster hablan desde el nodo que los envía** ([#791](https://github.com/MacRimi/ProxMenux/issues/791), reportado por [@Joshua1264](https://github.com/Joshua1264)): un nodo vecino que se va o vuelve se notifica como "Lost contact with node …" o "Contact with node … restored", con el tiempo que estuvo fuera de la membresía del clúster de este nodo. Cuando en ese momento era este nodo el que estaba fuera del quórum, el aviso añade que la causa puede estar en este nodo o en su red. Los avisos agrupados usan los mismos nombres.
- **Las alertas de CPU alta nombran los procesos que más consumen** ([PR #801](https://github.com/MacRimi/ProxMenux/pull/801), aportado por [@jcastro](https://github.com/jcastro), [discusión #727](https://github.com/MacRimi/ProxMenux/discussions/727)): una alerta de CPU alta sostenida enumera hasta tres procesos con su PID y su parte de la CPU del host, sin líneas de comandos.
- **Entrega silenciosa en Telegram para avisos y advertencias** ([PR #800](https://github.com/MacRimi/ProxMenux/pull/800), aportado por [@jcastro](https://github.com/jcastro), [discusión #686](https://github.com/MacRimi/ProxMenux/discussions/686)): una opción del canal de Telegram, desactivada por defecto, entrega sin sonido los mensajes INFO, WARNING y de recuperación; las alertas críticas siguen sonando.
- **Notificaciones en ruso** ([PR #807](https://github.com/MacRimi/ProxMenux/pull/807), aportado por [@jcastro](https://github.com/jcastro)): el Monitor incluye el catálogo de notificaciones en ruso, así que las notificaciones configuradas en ruso ya no llegan en inglés.
- **Modo de razonamiento para Ollama** ([PR #820](https://github.com/MacRimi/ProxMenux/pull/820), aportado por [@giuseppe99barchetta](https://github.com/giuseppe99barchetta)): el proveedor Ollama tiene un ajuste de modo de razonamiento: automático (el predeterminado del modelo), desactivado o activado. Desactivado, la opción recomendada, responde más rápido y deja más tokens para el texto de la notificación; los modelos que requieren razonamiento siguen usándolo.

## 💾 Backups

- **Restaurar un backup del host conserva las aplicaciones OCI del host**: los registros de las aplicaciones OCI, con sus operaciones pendientes y sus backups, nunca se borran ni se sustituyen al restaurar el backup del host de ProxMenux, en caliente o en el arranque; solo se añaden los que le faltan a este host. Lo mismo vale para las copias de esos registros en el clúster.
- **Los backups del host usan el namespace de PBS** ([issue #810](https://github.com/MacRimi/ProxMenux/issues/810), reportado por [@bartclone](https://github.com/bartclone)): los backups del host en Proxmox Backup Server van al namespace definido en el almacenamiento PBS, o en un destino añadido en ProxMenux, para las ejecuciones manuales y programadas, la retención, los listados, las restauraciones y la recuperación de claves, desde el menú y el Monitor. Las snapshots hechas antes en la raíz del datastore se siguen listando y se pueden restaurar.
- **Backups del host con HA en marcha** ([issue #821](https://github.com/MacRimi/ProxMenux/issues/821), reportado por [@Joshua1264](https://github.com/Joshua1264)): los archivos temporales que Proxmox escribe en `/etc/pve`, como los del gestor de HA, se dejan fuera de la copia, y un directorio cuyos archivos desaparecen mientras se copia se vuelve a copiar una vez en lugar de abortar el backup.
- **La configuración de arranque de las placas ARM en el backup del host**: `config.txt` y `cmdline.txt` del firmware de Raspberry Pi y el `extlinux.conf` de U-Boot se guardan cuando el host los tiene, y se restauran antes del reinicio; un `cmdline.txt` cuyo disco raíz no existe en el host se conserva tal cual.
- **Destinos de backup en filas compactas**: los destinos de la página Backup comparten el diseño de las listas de almacenamiento de la página Almacenamiento: una fila cada uno con su tipo, barra de uso, espacio usado y libre y sus acciones, y debajo el repositorio, el tipo y el origen.
- **Tareas de backup en tablas alineadas**: las tareas programadas del host y las tareas de backup de VMs y LXC muestran una fila por tarea bajo encabezados de columna (programación, almacenamiento o retención, próxima y última ejecución, estado), con el número de activas en el título; las filas de retención de almacenamiento y los datastores de PBS siguen las mismas columnas, y la lista de backups toma el estilo de filas de la lista de VMs.

## 🖥️ Proxmox Backup Server

- **Backup cifrado de la configuración de PBS** ([PR #806](https://github.com/MacRimi/ProxMenux/pull/806), aportado por [@jcastro](https://github.com/jcastro)): el menú de PBS hace un backup cifrado con `age` de `/etc/proxmox-backup` en `/root`, lo comprueba descifrándolo y lo guarda con modo 0600. No incluye el contenido de los datastores.

## 📝 Log2RAM

- **Log2RAM conserva el historial de los registros**: cuando rotar no consigue bajar la carpeta en RAM por debajo del 85 %, porque lo que la llena no es un registro que rota, la vigilancia ya no vuelve a rotar todos los registros cada diez minutos; espera hasta que la carpeta crece. También espera a la rotación diaria del sistema en lugar de hacerla fallar.
- **Actualizar una optimización pide reiniciar cuando lo necesita**: una actualización aplicada desde el menú o desde el Monitor que solo surte efecto en el próximo arranque, como Log2RAM mientras el journal y los registros de tareas siguen en RAM, pregunta si reiniciar ahora, como ya hacía la post-instalación. El reinicio pendiente se registra con lo que lo pidió, así que la salud del Monitor muestra «Los cambios de ProxMenux se aplican tras el próximo reinicio: log2ram» hasta que el host se reinicia. Log2RAM solo lo pide mientras esas carpetas siguen en RAM.

## 🧭 Menú e instalación

- **Instalar o actualizar ProxMenux ya no llena /tmp**: cada ejecución dejaba su copia del repositorio, de unos 500 MB, en `/tmp`, que Proxmox VE 9 mantiene en RAM, así que tras varias actualizaciones el host se quedaba sin memoria y llenaba su swap. El instalador elimina ahora su copia al terminar, y también las que dejaron las ejecuciones anteriores.
- **Una actualización muestra al momento los cambios de su catálogo**: un catálogo actualizado antes de actualizar ProxMenux ya no oculta las fichas, notas y recetas que trae la nueva versión; el menú y el Monitor las usan hasta su próxima actualización.
- **Los nombres de red persistentes migran los archivos de su primera versión**: la actualización reconoce los archivos `.link` de la primera versión sea cual sea el uso de mayúsculas de su dirección MAC, así que los elimina y los que escribe son los que se aplican ([#768](https://github.com/MacRimi/ProxMenux/issues/768)).
- **Desinstalar ProxMenux no deja nada en marcha**: el servicio de vigilancia de OCI se detiene y se elimina, y la desinstalación se detiene antes de eliminar nada cuando no se pueden actualizar primero las rutas de las aplicaciones multicontenedor.

## 🌐 Traducciones

- **Italiano al día para la 1.3.0** ([PR #825](https://github.com/MacRimi/ProxMenux/pull/825), aportado por [@f3rs3n](https://github.com/f3rs3n)): el Monitor, la consola y la documentación en italiano, con la nueva guía de Plugins.
- **Mejor francés en el menú** ([PR #831](https://github.com/MacRimi/ProxMenux/pull/831), aportado por [@grumlu](https://github.com/grumlu)): se reescriben 80 textos del menú en francés, con corrección de las palabras que quedaban en inglés, del espaciado roto antes de los dos puntos y de las expresiones incorrectas.
- **El español llama a las VMs y a los contenedores LXC por su nombre**: el Monitor, el menú y la documentación dicen VM y LXC donde decían «invitado», y el acceso de invitado de Samba conserva su nombre habitual. Los textos de la auditoría de seguridad y del cortafuegos de VMs y LXC se leen con naturalidad.
- **Analizar espacio se lee bien en todos los idiomas**: los thin pools, las snapshots, los snippets y las imágenes ISO se nombran como los nombra Proxmox VE en cada idioma, y en un almacenamiento que solo guarda backups la lista de VMs y LXC se titula Backups.

## 📚 Documentación y web

- **Documentación de las VMs desde imágenes cloud**: una página nueva, «VM desde imagen cloud», explica qué son las imágenes cloud y cloud-init, cada paso del asistente, cómo iniciar sesión en la máquina, cómo cambiar después su configuración y cómo clonar plantillas.
- **Documentación de las VMs desde plantillas**: una página nueva, «VM desde plantilla», explica cómo preparar una plantilla de Windows, qué hace el script dentro de Windows, cómo convertirla y cómo crear máquinas desde plantillas de Linux y Windows.
- **Guías en inglés e italiano revisadas con ProxMenux** ([PR #826](https://github.com/MacRimi/ProxMenux/pull/826) y [PR #827](https://github.com/MacRimi/ProxMenux/pull/827), aportado por [@f3rs3n](https://github.com/f3rs3n)): las páginas sobre VMs, cloud-init, plantillas, plugins y la red de OCI describen lo que hace ProxMenux.
- **Los enlaces de documentación se abren en el idioma correcto**: las insignias Docs escritas en las Notas de las aplicaciones OCI, los LXC y las VMs siguen el idioma de ProxMenux, y un enlace sin idioma, incluidos los que ya están en Notas existentes, abre la misma página en el idioma del visitante en lugar de una página no encontrada.

## 🙏 Agradecimientos

- **[@jcastro](https://github.com/jcastro)** — el análisis y la limpieza del almacenamiento, la protección de actualizaciones de las aplicaciones OCI, la recuperación más segura de las sustituciones de imagen interrumpidas, el backup cifrado de la configuración de PBS, la entrega silenciosa en Telegram, los procesos que más consumen en las alertas de CPU alta, las snapshots con aviso de antigüedad, las pruebas SMART de SAS, la detección de OmniRoute, las notificaciones en ruso, y PrivateBin, MovieClaw, Penpot, Documenso e Internxt WebDAV en el catálogo.
- **[@Vaso73](https://github.com/Vaso73)** — el cortafuegos de cada VM y LXC, los visores de actualización que se cierran limpiamente, la barra de acciones de los LXC en tabletas y el detector de prueba para aplicaciones OCI.
- **[@WRCAs](https://github.com/WRCAs)** — el nombre de la aplicación en las confirmaciones de actualización, las marcas de reinicio de ramas de kernel anteriores, y la petición que dio lugar a la protección de actualizaciones.
- **[@f3rs3n](https://github.com/f3rs3n)** — la traducción al italiano para la 1.3.0 y las guías en inglés e italiano revisadas con ProxMenux.
- **[@grumlu](https://github.com/grumlu)** — los menús en francés.
- **[@MondoBoricua](https://github.com/MondoBoricua)** — MT3K PPTP Client.
- **[@giuseppe99barchetta](https://github.com/giuseppe99barchetta)** — el modo de razonamiento de Ollama.
- **[@gnacho](https://github.com/gnacho)** — EasyZFS, la primera app que funciona dentro del Monitor.
- **Nguyễn Hưng** — el reporte responsable de un problema de seguridad corregido en esta versión.
- **Todos los que han reportado un problema o sugerido una aplicación**, citados junto a cada cambio.

## 2026-11-26

### Nueva versión ProxMenux v1.2.9

![ProxMenux 1.2.9](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_129.png)

ProxMenux 1.2.9 pasa directamente a estable, sin beta, para que todos reciban sus correcciones a la vez: Proxmox VE 9.2.33 y posteriores mantienen una nueva línea de identidad en cada contenedor, y OCI manager Apps necesita esta versión para seguir actualizando y modificando aplicaciones allí. También corrige cuatro problemas de seguridad en ProxMenux Monitor, por lo que se recomienda actualizar.

**ProxMenux Monitor** incorpora varios usuarios con perfiles, inicio de sesión con cuentas de Proxmox VE y de OpenID Connect, una pestaña Catálogo con todo lo que ProxMenux puede instalar o ejecutar, y asistentes para crear y eliminar LXC. **OCI manager Apps** añade decenas de aplicaciones, pasa los dispositivos USB por su identidad, actualiza más rápido y conserva lo que cambias en Proxmox, también en las pilas. ProxMenux Monitor funciona ahora en hosts ARM64, y ProxMenux habla ruso.

Un agradecimiento especial a [@jcastro](https://github.com/jcastro), [@Vaso73](https://github.com/Vaso73), [@f3rs3n](https://github.com/f3rs3n), [@MaEscalanteHe](https://github.com/MaEscalanteHe), [@domotick](https://github.com/domotick), [@dodog](https://github.com/dodog), [@Umnov91](https://github.com/Umnov91), [@devil1210](https://github.com/devil1210), [@danibauti94](https://github.com/danibauti94), [@phyrexia](https://github.com/phyrexia), [@gskbyte](https://github.com/gskbyte) y [@ilopmar](https://github.com/ilopmar) por sus contribuciones, traducciones y revisiones, a Rajan Nagarajan, Liam Giannini y hackchang por reportar problemas de seguridad de forma responsable, y a todos los que han reportado un problema o probado los cambios.

---

## 🔒 Seguridad

- **ProxMenux Monitor sirve sus archivos estáticos solo desde su propia carpeta** (reportado por Rajan Nagarajan): una petición manipulada a la ruta de los archivos estáticos de la interfaz web podía leer un archivo de fuera de esa carpeta sin iniciar sesión. La ruta rechaza ahora cualquier ruta que salga de ella. Afecta a ProxMenux Monitor de la 1.1.7 a la 1.2.8; se recomienda actualizar.
- **Un Monitor nuevo ya no se abre a cualquiera que llegue a él** (reportado por hackchang): hasta que su propietario establece una contraseña, o elige el acceso de solo lectura o el acceso abierto conociendo el riesgo, una instalación nueva solo sirve su pantalla de primer arranque, protegida por el código de configuración que muestra el instalador. Afecta a ProxMenux Monitor de la 1.1.7 a la 1.2.8; consulta *El propietario elige cómo se accede al Monitor* más abajo.
- **Leer el almacenamiento de snippets ya no lo modifica** (reportado por Liam Giannini): la petición que lista los almacenamientos que pueden guardar snippets requiere un administrador y solo lee, así que ya no activa los snippets en el almacenamiento `local`. Afecta a ProxMenux Monitor de la 1.2.1.1 a la 1.2.8.
- **El Monitor no revela nada del host ni de la cuenta antes de iniciar sesión** (reportado por IS): la página de inicio de sesión ya no recibe el nombre de la cuenta ni si usa la verificación en dos pasos, y `/api/system-info` solo responde si el host está sano, que es lo que leen comprobadores como Uptime Kuma. El nombre del host, el tiempo de actividad y los datos de seguridad requieren una sesión o un token. Afecta a ProxMenux Monitor 1.2.8 y anteriores.

## 📦 OCI manager Apps — instalación y actualizaciones

- **Actualizar y Modificar funcionan en Proxmox VE 9.2.33 y posteriores** ([#731](https://github.com/MacRimi/ProxMenux/issues/731), reportado por [@jarvislamejor](https://github.com/jarvislamejor) y confirmado por [@ajmasia](https://github.com/ajmasia)): Proxmox mantiene ahora una línea `meta:` de solo lectura con la hora de creación y la identidad de cada contenedor, y la renueva por su cuenta. OCI manager Apps ya no la toma por un ajuste fuera de su perfil ni por un cambio hecho por otra persona durante una actualización. En Proxmox VE 9.3, que no permite restaurar un backup sobre un contenedor con otra identidad, una actualización que falla después de sustituir el contenedor sigue restaurando la instalación anterior ([PR #741](https://github.com/MacRimi/ProxMenux/pull/741), aportado por [@jcastro](https://github.com/jcastro)).
- **Una aplicación restaurada vuelve a poder escribir en sus volúmenes**: en almacenamiento LVM, una restauración deja la raíz de cada volumen gestionado a nombre del root del contenedor, y una aplicación que no se ejecuta como root, como OpenCloud o Lemonade, dejaba de poder escribir en ella. La vuelta atrás de una actualización fallida, la recuperación de una pila y la recuperación de un backup restaurado en OCI Manage devuelven a cada raíz el propietario que le dio la instalación (detectado por [@jcastro](https://github.com/jcastro) al probar Lemonade).
- **Los dispositivos USB siguen con su contenedor tras un reinicio**: un SAI, un adaptador Zigbee o Z-Wave o cualquier dispositivo USB se pasa por su fabricante, producto, número de serie y puerto en lugar del número que le asigna el kernel, así que el contenedor sigue arrancando y lo encuentra cuando ese número cambia. Una regla udev del host permite al contenedor escribir solo en ese dispositivo, y un adaptador serie conserva la ruta que usa la aplicación. Las aplicaciones instaladas pasan a este sistema en su siguiente actualización o Modificar, igual que los contenedores de una aplicación multicontenedor como Immich o Nextcloud. Cuando un dispositivo vuelve mientras su contenedor está en marcha, el contenedor se reinicia solo para que la aplicación lo encuentre de nuevo.
- **NUT Server vigila todos los SAI del host**: la instalación toma todos los SAI encontrados por USB (la avanzada te permite elegirlos), propone el driver de NUT que necesita cada fabricante y escribe la configuración de todos ellos cada vez que se crea el contenedor. Dos SAI del mismo modelo se distinguen por su número de serie o su puerto USB, con un aviso cuando NUT no ha podido distinguirlos.
- **Las pilas conservan lo que cambias en Proxmox en cada actualización**: la RAM, los núcleos, las variables, el nombre del host, el tamaño de disco y el arranque con el host definidos en Proxmox en un miembro de Immich, Nextcloud, Paperless o Tandoor se mantienen tras cualquier número de actualizaciones o recreaciones. Todas las pilas incorporan ahora estos cambios a su registro igual que una aplicación individual.
- **Modificar funciona en todos los contenedores de una pila**: cualquier miembro, incluidas la base de datos y la caché, puede cambiar su CPU, RAM y swap (aplicados sin reiniciar), sus variables de entorno y sus rutas y dispositivos adicionales, desde el menú y desde el Monitor. En Immich, el CPU_CORES del servidor sigue a sus núcleos, y cambiar el reconocimiento entre CPU y GPU ya no reduce la RAM que hayas definido. Sus pruebas de dispositivos las puso al día [@f3rs3n](https://github.com/f3rs3n) ([PR #678](https://github.com/MacRimi/ProxMenux/pull/678)).
- **Modificar cambia las rutas de una aplicación, no solo las añade**: *Rutas* lista todas las rutas del contenedor. Cualquier ruta montada desde el host, incluida la propia de la aplicación, puede apuntar a otro directorio del host, y las rutas adicionales pueden pasar a solo lectura o eliminarse, en aplicaciones individuales y en todos los contenedores de una pila. Un volumen del contenedor eliminado se borra con sus datos una vez confirmado, y los datos propios de la aplicación nunca se eliminan.
- **Los directorios del host pueden asignar el usuario del contenedor a un usuario del host** ([PR #607](https://github.com/MacRimi/ProxMenux/pull/607), aportado por [@jcastro](https://github.com/jcastro), solicitado en la [issue #518](https://github.com/MacRimi/ProxMenux/issues/518) por [@JMarcosHP](https://github.com/JMarcosHP)): la instalación avanzada y Modificar ofrecen **Mapeo de usuarios del punto de montaje (idmap)** para cada directorio del host de una aplicación sin privilegios de un solo contenedor, con valores predefinidos para el root del contenedor o el usuario de la aplicación y un mapeo personalizado. Los archivos escritos en el contenedor pertenecen al UID/GID del host elegido, los archivos existentes conservan sus propietarios, y el mapeo se mantiene en Actualizar, Modificar, la recreación y la restauración. Proxmox valida cada mapeo, y se rechazan los mapeos sobre el root del host, los directorios NFS y los montajes anidados.
- **Elige el VMID de cada contenedor de una pila** ([PR #674](https://github.com/MacRimi/ProxMenux/pull/674), aportado por [@jcastro](https://github.com/jcastro), solicitado en la [issue #648](https://github.com/MacRimi/ProxMenux/issues/648) por [@jairignaciogg](https://github.com/jairignaciogg)): la instalación avanzada puede dar a cada servicio su propio VMID en lugar de un bloque consecutivo, en las pilas de Compose, Immich, Nextcloud, Paperless, Tandoor y la suite Arr. Los ID se comprueban frente a todas las VM y LXC del clúster antes de crear nada.
- **Los miembros de una pila sin dirección de LAN llegan a internet**: como en una red de Docker, un miembro que solo está en la red privada, como un navegador sin interfaz o un worker, sale a través del contenedor principal, y nada de fuera de la aplicación puede abrirle una conexión. El host conserva su propio ajuste de reenvío. Las instalaciones nuevas lo reciben; las pilas instaladas antes mantienen su red como estaba.
- **Las pilas conservan su dirección de LAN en las URL de la aplicación tras una actualización de imagen**: la dirección que se escribe una vez que la pila es accesible en la LAN, como en Seafile, Snipe-IT o Baserow, se guarda también en el registro, así que una actualización ya no vuelve a poner la privada.
- **Las pilas de Compose aparecen en el Monitor con su nombre y su dirección web**: el contenedor principal de una pila como Blinko, Planka o Sure se registra como la aplicación, con su enlace, en lugar del nombre de su servicio de Compose, como «web», sin dirección. Las pilas registradas antes se corrigen la próxima vez que arranca el Monitor, salvo que su nombre se haya cambiado a mano.
- **Se instalan los archivos Compose con montajes tmpfs** ([PR #619](https://github.com/MacRimi/ProxMenux/pull/619) y [PR #623](https://github.com/MacRimi/ProxMenux/pull/623), aportado por [@jcastro](https://github.com/jcastro)): `tmpfs:` y los `volumes` de tipo tmpfs pasan a ser un montaje volátil del LXC con su tamaño, permisos y propietario, en aplicaciones individuales y en cada miembro de una pila, y el resumen previo a la instalación muestra su tamaño. Las actualizaciones los generan de la misma forma.
- **Las pilas fijan su dirección de LAN antes del primer arranque** ([PR #620](https://github.com/MacRimi/ProxMenux/pull/620), aportado por [@jcastro](https://github.com/jcastro)): una URL de la aplicación que indica la dirección de LAN de la pila, como `EXTRA_PUBLIC_URLS`, se define antes de que arranque su servicio web, así que la primera comprobación se supera.
- **Los volúmenes pertenecen al usuario con el que se ejecuta la imagen** ([#728](https://github.com/MacRimi/ProxMenux/issues/728), reportado por [@ajmasia](https://github.com/ajmasia)): una imagen que se ejecuta con un usuario distinto de root, sin variables PUID/PGID, recibe sus volúmenes nuevos con ese usuario como propietario, así que puede escribir en ellos desde el primer arranque. Variables como PUID/PGID y `volume_owner` siguen teniendo prioridad.
- **Un comando con comillas arranca tal como está escrito** ([#729](https://github.com/MacRimi/ProxMenux/issues/729), reportado por [@ajmasia](https://github.com/ajmasia)): un `command` de Compose como `sh -c "... awk '{print $4}' ..."` llega entero al contenedor, y un argumento que contiene los dos tipos de comillas, que LXC no puede arrancar, detiene la instalación y se nombra en el mensaje.
- **Una aplicación sin comprobación de estado tiene que seguir en marcha para terminar la instalación**: cuando se detiene en sus primeros segundos, la instalación se detiene ahí y guarda sus mensajes de consola en el registro en lugar de darla por instalada.
- **Cada motivo por el que no se puede instalar un archivo Compose se explica con palabras**: una ruta en memoria (tmpfs) con una opción que no se puede aplicar, sus propias redes, un driver de logging, un runtime o un modo de red que no se pueden usar y los demás casos que detecta la revisión muestran ahora una frase en el idioma del usuario en lugar de un código interno.
- **Se instalan y se actualizan las imágenes con rutas absolutas en sus capas** ([PR #662](https://github.com/MacRimi/ProxMenux/pull/662), aportado por [@jcastro](https://github.com/jcastro)): algunas imágenes de editores, como las versiones recientes de Tailscale, nombran sus archivos `/usr/local/bin/...`, lo que la importación OCI de Proxmox rechaza. ProxMenux prepara ahora una copia compatible de la imagen antes de detener la aplicación, así que la actualización nunca empieza cuando la imagen no se puede importar, y la imagen original y su digest quedan intactos.
- **Las imágenes sin /etc/passwd se actualizan igual que se instalan**: las imágenes construidas desde cero que se ejecutan con un usuario numérico, como DDNS Updater, se actualizan y se recrean a partir de la misma copia temporal con `/etc/passwd` y `/etc/group` que usa su instalación, que Proxmox necesita para crear el contenedor. La imagen descargada conserva su digest.
- **Las imágenes sin archivos de DNS llegan a la red** ([PR #650](https://github.com/MacRimi/ProxMenux/pull/650), aportado por [@jcastro](https://github.com/jcastro)): una imagen que viene sin `/etc/resolv.conf` o `/etc/hosts` los recibe antes de su primer arranque, a partir de los ajustes de DNS del contenedor o del host.
- **Una aplicación se vuelve a instalar sin llegar a su registro**: cuando se elimina una aplicación, su última imagen descargada se queda en el almacenamiento de plantillas, y volver a instalarla con el registro inaccesible usa esa imagen, con un aviso. Una actualización la lleva a la versión actual en cuanto el registro es accesible.
- **Las copias de imagen funcionan en sistemas de archivos que rechazan las copias rápidas** ([PR #608](https://github.com/MacRimi/ProxMenux/pull/608), aportado por [@jcastro](https://github.com/jcastro)): cuando no se permite un reflink, el archivo se copia de forma normal en lugar de detener la instalación.
- **Las actualizaciones de pilas reutilizan la imagen que ya verificaron** ([PR #612](https://github.com/MacRimi/ProxMenux/pull/612), aportado por [@jcastro](https://github.com/jcastro)): Actualizar y Recrear comprueban el archivo guardado de cada miembro y lo usan en lugar de descargarlo de nuevo; un archivo cambiado o dañado se descarga como siempre.
- **Actualizaciones más rápidas de aplicaciones y pilas** ([PR #651](https://github.com/MacRimi/ProxMenux/pull/651) y [PR #654](https://github.com/MacRimi/ProxMenux/pull/654), aportado por [@jcastro](https://github.com/jcastro)): en una pila, los miembros cuya imagen no ha cambiado se quedan en su sitio, y una pila sin imagen nueva no se detiene en absoluto. Los datos de un contenedor se guardan en un pequeño marcador en lugar de volver a extraer la imagen, y Proxmox se lee a través de su propia API en lugar de lanzar la línea de comandos en cada comprobación. En las pruebas, una actualización completa tardó aproximadamente la mitad.
- **Varias actualizaciones de una vez, sin esperas entre ellas** ([PR #654](https://github.com/MacRimi/ProxMenux/pull/654), aportado por [@jcastro](https://github.com/jcastro)): cuando se seleccionan varias aplicaciones, primero se hacen todas las preguntas y después las actualizaciones se ejecutan una tras otra sin pausas. La cola se detiene en el primer fallo salvo que se elija lo contrario, y termina con un resumen de cada aplicación y del tiempo que tardó.
- **Las imágenes guardadas obsoletas se descartan al instante** ([PR #656](https://github.com/MacRimi/ProxMenux/pull/656), aportado por [@jcastro](https://github.com/jcastro)): una imagen guardada que no es la que se va a instalar se reconoce por su manifiesto antes de leer sus capas, así que ya no cuesta una comprobación completa de cada capa. Una imagen que se reutiliza se sigue comprobando entera.
- **Una actualización fallida restaura sola la instalación anterior** ([PR #583](https://github.com/MacRimi/ProxMenux/pull/583), aportado por [@jcastro](https://github.com/jcastro)): cuando la imagen nueva falla después de que el contenedor ya se haya cambiado, Actualizar y Modificar ejecutan la misma recuperación protegida que «Recuperar la instalación anterior» en el menú, así que la aplicación vuelve a su imagen anterior con sus datos. El paso de recuperación sigue en el menú para los casos que no puede restaurar de forma segura.
- **Open WebUI conserva sus sesiones y la autenticación en dos pasos al actualizar**: la clave secreta que la imagen genera en su primer arranque estaba fuera del volumen de datos, así que cada actualización creaba otra, cerraba la sesión de todos los usuarios y, con la autenticación en dos pasos activada, impedía arrancar la aplicación. La actualización pasa ahora al contenedor nuevo la clave existente, y las instalaciones nuevas la generan como un ajuste de la aplicación.
- **Un comando de arranque que apunta a un fichero añadido dentro del contenedor se detecta antes de parar nada**: cuando el comando de arranque fijado en Proxmox ejecuta un fichero que no está en la nueva imagen, la actualización se detiene sin tocar la aplicación e indica cómo volver al comando de arranque de la imagen.
- **Experimental: puntos de recuperación ZFS y capas compartidas** ([PR #655](https://github.com/MacRimi/ProxMenux/pull/655) y [PR #657](https://github.com/MacRimi/ProxMenux/pull/657), aportado por [@jcastro](https://github.com/jcastro)): dos opciones, desactivadas por defecto. `PROXMENUX_OCI_RECOVERY=auto` hace un snapshot ZFS de la aplicación en lugar de un backup de vzdump antes de sustituir su imagen; es un punto de recuperación local, no un backup portable. `PROXMENUX_OCI_LAYER_CACHE=1` conserva las capas descargadas para que las imágenes que las comparten descarguen menos.
- **Menos actualizaciones atascadas a medias** ([issue #666](https://github.com/MacRimi/ProxMenux/issues/666), reportado por [@jarvislamejor](https://github.com/jarvislamejor)): crear un contenedor ya no mantiene ocupado su disco nuevo mientras muestra el progreso, y un contenedor que queda bloqueado como `mounted` por un desmontaje fallido se desbloquea en cuanto no hay nada montado, así que los backups ya no fallan por él. Una configuración de miembro cambiada nombra ahora los ajustes que han cambiado, un entrypoint relativo en una imagen nueva detiene la actualización antes de tocar el contenedor, y *Recuperar la instalación anterior* libera un registro que una operación ya terminada dejó pendiente. Un `lock: mounted` guardado por error en el registro de un miembro de una pila, de un momento en que estaba montado, ya no detiene todas las actualizaciones posteriores con «Una configuración de miembro cambió durante la preparación».
- **La primera actualización tras reiniciar el host acepta las carpetas de sistema compartidas** ([issue #668](https://github.com/MacRimi/ProxMenux/issues/668), reportado por [@nortuzar](https://github.com/nortuzar)): las carpetas bajo `/run`, `/dev`, `/proc` y `/sys` que comparte una receta, como `/run/dbus` para Home Assistant, vuelven con otro inodo cada vez que arranca el host. Ahora se reconocen por su sistema de archivos, así que la actualización ya no se detiene con «Una fuente compartida no coincide con su identidad registrada».
- **Los dispositivos añadidos desde la interfaz de Proxmox ya no detienen una actualización** ([issue #603](https://github.com/MacRimi/ProxMenux/issues/603), reportado por [@fernando-maqueda-rufo](https://github.com/fernando-maqueda-rufo)): Proxmox escribe la ruta de un dispositivo que añade él mismo como `dev0: /dev/dri/renderD128,gid=993`, sin `path=`. Actualizar, Modificar, la adopción y la actualización de pilas como Immich leen ahora las dos formas, así que estos contenedores se actualizan en lugar de detenerse con «dictionary update sequence element #0 has length 1» o «Dispositivo Immich sin una traducción validada».
- **Se conserva el grupo de un dispositivo dentro del contenedor** ([PR #601](https://github.com/MacRimi/ProxMenux/pull/601), aportado por [@jcastro](https://github.com/jcastro)): cuando una GPU o un dispositivo tiene dentro del contenedor un GID distinto al del host, por ejemplo `44` para `video`, Actualizar, Modificar y la recreación lo conservan, también cuando se cambió en Proxmox después de la última operación. El dispositivo del host se sigue verificando como antes, y las aplicaciones que usan una GPU NVIDIA, que llega a través de su runtime sin un grupo de dispositivo propio, se actualizan y se modifican como siempre.
- **Los backups y las instalaciones funcionan con una umask restrictiva** ([PR #597](https://github.com/MacRimi/ProxMenux/pull/597) y [PR #598](https://github.com/MacRimi/ProxMenux/pull/598), aportado por [@jcastro](https://github.com/jcastro)): con `umask 077` en el host, el backup en Proxmox Backup Server previo a una actualización y la creación de una aplicación nueva ya no fallan con errores de permisos. La caché de imágenes y los registros guardados conservan sus permisos privados.
- **Las aplicaciones de varios contenedores que sirven HTTPS se instalan correctamente** ([PR #591](https://github.com/MacRimi/ProxMenux/pull/591), aportado por [@jcastro](https://github.com/jcastro)): la comprobación al final de la instalación acepta el certificado que genera la propia imagen, como ya hacía la instalación de un solo contenedor.
- **Las aplicaciones se abren desde la dirección que muestra la instalación**: la comprobación de arranque pide ahora `https://IP/` en lugar de `https://IP:443/`, la dirección que envía un navegador. Una aplicación que confía en el host de su primera petición, como Nextcloud, se abre desde la dirección de LAN sin un error de dominio no fiable.
- **A un contenedor en alta disponibilidad se le indica qué hacer antes de descargar nada**: Actualizar y Modificar siguen sin poder sustituir un contenedor que gestiona HA, y ahora se detienen en la primera comprobación, antes de la descarga de la imagen, con los pasos para sacarlo de HA, repetir la operación y volver a añadirlo.
- **Las actualizaciones respetan el tiempo de apagado de cada aplicación** ([PR #625](https://github.com/MacRimi/ProxMenux/pull/625), aportado por [@jcastro](https://github.com/jcastro)): el margen de parada que declara una aplicación se aplica a las actualizaciones, las recuperaciones y las paradas de pilas, y una recuperación comprueba la aplicación en su interfaz de Proxmox.
- **Cada nodo lista solo sus propias aplicaciones**: *Gestionar aplicaciones OCI instaladas* muestra los contenedores que aloja el nodo, así que uno migrado a otro nodo del clúster se gestiona allí y ya no aparece en el nodo del que salió. Su registro se queda en ese nodo como historial.
- **Instalar desde el menú OCI carga todos los auxiliares que necesita**, incluido el que libera un contenedor que ha quedado bloqueado mientras estaba montado.
- **La instalación y la actualización muestran cómo avanzan la descarga de la imagen y su comprobación**: la descarga muestra los MiB recibidos, el porcentaje, las capas y los segundos, también al actualizar una aplicación o una pila, y la comprobación de integridad muestra los MiB comprobados y el porcentaje, tanto en instalaciones como en actualizaciones.
- **El resumen de la instalación se lee por grupos**: el contenedor y sus recursos, sus datos, su red, sus variables y su arranque aparecen separados, cada ruta muestra su destino debajo, las variables se colocan en dos columnas alineadas y una pila muestra sus recursos una sola vez.
- **OCI manager Apps se abre unas tres veces más rápido** ([PR #663](https://github.com/MacRimi/ProxMenux/pull/663), aportado por [@jcastro](https://github.com/jcastro)): el menú reutiliza los datos del catálogo que preparó la última vez, hasta que cambia cualquier archivo del catálogo, y comprueba sus módulos de Python sin cargarlos dos veces. Instalar una aplicación sigue leyendo y validando su receta.
- **Las aplicaciones nuevas llegan sin esperar a una actualización de ProxMenux** ([PR #582](https://github.com/MacRimi/ProxMenux/pull/582), aportado por [@jcastro](https://github.com/jcastro)): OCI Manager se abre al instante (aproximadamente el doble de rápido que antes: la versión de Proxmox se lee de la base de datos de paquetes) con su catálogo local y busca aplicaciones nuevas y correcciones de recetas en segundo plano, sin interrumpir el menú (un catálogo nuevo aparece la próxima vez que se dibuja el menú), desde `main` en los hosts estables y desde `develop` en el programa beta. Cuando hay aplicaciones nuevas, la entrada del catálogo en el menú indica cuántas y abre su lista, listas para instalar; siguen siendo nuevas hasta que se abre esa lista. Si no las hay, la entrada es **Actualizar catálogo**, que vuelve a comprobar bajo demanda y lo indica si no ha podido. Solo se descargan archivos del catálogo, cada uno comprobado frente a su hash de Git; una receta que necesita un motor más reciente espera hasta que se actualiza ProxMenux, y las copias antiguas del catálogo se limpian.
- **El primer *Actualizar catálogo* siempre se ejecuta** ([PR #664](https://github.com/MacRimi/ProxMenux/pull/664), aportado por [@jcastro](https://github.com/jcastro)): elegirlo justo después de abrir el menú inicia la actualización, aunque la comprobación automática acabe de terminar.
- **Las aplicaciones nuevas llegan traducidas**: actualizar el catálogo trae también las traducciones de sus textos de la misma versión, así que la ficha de una aplicación añadida después de la instalación muestra su eslogan y su descripción en el idioma del menú y del Monitor en lugar de en inglés. Solo se descargan los archivos de idioma que han cambiado.
- **Actualizar el catálogo muestra su progreso**: *Actualizar catálogo* abre una barra de progreso con cada paso, desde la comprobación de la versión del catálogo hasta su aplicación, y cuenta los archivos a medida que se descargan.
- **El menú OCI muestra cuántas aplicaciones hay instaladas**: la entrada para gestionarlas lleva el número de contenedores instalados, leído de sus registros guardados sin esperar a Proxmox, y todos los contadores del menú se alinean en una columna en todos los idiomas.
- **Cada contenedor de un stack aparece con el nombre de su aplicación**: en las listas de aplicaciones OCI instaladas y de actualizaciones, los contenedores de un stack muestran el nombre de la aplicación y su papel, como *BookOrbit · postgres*, en lugar del nombre de su servicio de Compose.
- **La búsqueda del menú encuentra cada palabra de un nombre unido con mayúsculas**: «craft» encuentra CADCraft, DeckCraft y todas las demás aplicaciones de ArtCraft, y «cad» encuentra CADCraft, como en la pestaña Catálogo del Monitor.

## 🧭 Catálogo OCI — aplicaciones nuevas

- **Proxmox Backup Server, Datacenter Manager y Mail Gateway, Windows, Windows ARM y ChromeOS Flex se incorporan al catálogo** (imágenes de Dockur): cada uno en un LXC sin privilegios con una contraseña generada en la instalación. Windows y ChromeOS se ejecutan como una máquina virtual QEMU dentro del LXC, con un menú para elegir la versión de Windows o el canal de ChromeOS; Windows ARM se ofrece en hosts ARM64.
- **HedgeDoc, Planka, Sure, UniFi Network Application y ArchiveBox se incorporan al catálogo**: aplicaciones que esperaban poder ejecutar varios contenedores se instalan ahora con su propio PostgreSQL, MongoDB o Redis, con las contraseñas y las claves generadas en la instalación y la cuenta de administrador mostrada al final cuando la aplicación tiene una. UniFi Network Application con MongoDB sustituye a la imagen de UniFi Controller, que ya no se mantiene, y ArchiveBox instala su versión actual como un solo contenedor.
- **Karakeep se incorpora al catálogo**: enlaces, notas e imágenes guardados en un mismo sitio, con búsqueda de texto completo mediante Meilisearch y su Chrome sin interfaz obteniendo el título, las imágenes y una copia de cada página. Cada servicio se ejecuta en su propio LXC sin privilegios, con las claves generadas en la instalación, y solo Karakeep puede llegar a Chrome.
- **Mindwtr se incorpora al catálogo**: la aplicación de tareas GTD con su aplicación web y su propio servidor de sincronización, en dos LXC. La aplicación web reenvía la API de sincronización al servidor, así que las aplicaciones de navegador, escritorio y móvil se sincronizan a través de una sola dirección con el token generado durante la instalación.
- **BookOrbit se incorpora al catálogo** ([PR #645](https://github.com/MacRimi/ProxMenux/pull/645), aportado por [@devil1210](https://github.com/devil1210)): la plataforma de lectura y gestor de biblioteca para eBooks y novelas ligeras, con su PostgreSQL con pgvector en un segundo LXC. Los libros van en un directorio del host o en un volumen del contenedor. Las pilas de Compose que usan la imagen `pgvector/pgvector` reciben el mismo tratamiento de base de datos que PostgreSQL.
- **Byparr se incorpora a la *Suite Arr*** ([PR #647](https://github.com/MacRimi/ProxMenux/pull/647), aportado por [@devil1210](https://github.com/devil1210)): un sustituto de FlareSolverr para Prowlarr, Jackett y las demás aplicaciones *Arr, para superar las páginas de desafío de Cloudflare.
- **Zabbix se incorpora al catálogo** ([PR #689](https://github.com/MacRimi/ProxMenux/pull/689), aportado por [@jcastro](https://github.com/jcastro)): Zabbix 7.0 LTS con su interfaz web, su servidor y PostgreSQL, cada uno en su propio LXC sin privilegios, con la contraseña de la base de datos generada en la instalación y los datos de exportación y de traps SNMP del servidor guardados en volúmenes con backup.
- **Seafile CE se incorpora al catálogo** ([PR #690](https://github.com/MacRimi/ProxMenux/pull/690), aportado por [@jcastro](https://github.com/jcastro)): sincronización y uso compartido de archivos con su MariaDB y su Redis en sus propios LXC, todas las contraseñas generadas en la instalación y el servidor de archivos en Go activado.
- **PeerTube se incorpora al catálogo** ([PR #691](https://github.com/MacRimi/ProxMenux/pull/691), aportado por [@jcastro](https://github.com/jcastro)): la plataforma de vídeo con PostgreSQL y un Redis protegido con contraseña, una comprobación que rechaza un nombre de host público mal formado antes del primer arranque y 32 GB para vídeos por defecto.
- **netboot.xyz se incorpora al catálogo** ([PR #693](https://github.com/MacRimi/ProxMenux/pull/693), aportado por [@jcastro](https://github.com/jcastro)): un menú de arranque PXE para instalar sistemas o ejecutar herramientas de rescate por la red. Sus recursos pueden estar en una carpeta del host, y los consejos indican las opciones de DHCP que hay que configurar y avisan de que su interfaz web en el puerto 3000 no tiene inicio de sesión.
- **Music Assistant se incorpora al catálogo** ([PR #688](https://github.com/MacRimi/ProxMenux/pull/688), aportado por [@jcastro](https://github.com/jcastro)): la biblioteca musical y servidor de streaming, con la carpeta de música del host montada en solo lectura en `/media`.
- **Dispatcharr se incorpora al catálogo** ([PR #695](https://github.com/MacRimi/ProxMenux/pull/695), aportado por [@jcastro](https://github.com/jcastro)): streams IPTV, canales y guías de programación, con su PostgreSQL, su Redis y sus servicios internos integrados, accesibles solo dentro del contenedor.
- **Plik y Roundcube se incorporan al catálogo** ([PR #696](https://github.com/MacRimi/ProxMenux/pull/696), aportado por [@jcastro](https://github.com/jcastro)): uso compartido temporal de archivos, con un aviso de que las subidas son anónimas por defecto, y un webmail para un servidor IMAP y SMTP existente cuya clave de sesión se genera en la instalación y se conserva en las actualizaciones.
- **Rallly se incorpora al catálogo** ([PR #697](https://github.com/MacRimi/ProxMenux/pull/697), aportado por [@jcastro](https://github.com/jcastro)): encuestas para reuniones con un PostgreSQL privado, SMTP opcional, correo del administrador, correos permitidos y ajustes de registro, y una comprobación que se detiene con un mensaje claro cuando un ajuste de verdadero/falso tiene otro valor.
- **OmniTools se incorpora al catálogo** ([PR #707](https://github.com/MacRimi/ProxMenux/pull/707), aportado por [@jcastro](https://github.com/jcastro)): herramientas cotidianas para imágenes, vídeo, archivos PDF, texto y datos que se ejecutan en el navegador, así que los archivos nunca salen del dispositivo que los abre, en un solo LXC sin privilegios.
- **TP-Link Omada Controller se incorpora al catálogo** ([PR #713](https://github.com/MacRimi/ProxMenux/pull/713), aportado por [@danibauti94](https://github.com/danibauti94)): el controlador para puntos de acceso, switches y gateways Omada en un LXC sin privilegios, con sus puertos de descubrimiento y gestión en la propia dirección del contenedor y sus datos y registros en volúmenes con backup.
- **Nutify se incorpora al catálogo** ([PR #719](https://github.com/MacRimi/ProxMenux/pull/719), aportado por [@danibauti94](https://github.com/danibauti94)): la interfaz web para Network UPS Tools, con paneles en tiempo real de batería, carga y tensión, alertas e informes, para un SAI USB pasado a su LXC o un servidor NUT remoto. Sus datos, sus registros y su certificado están en volúmenes con backup.
- **Dell iDRAC Fan Controller se incorpora al catálogo** ([PR #720](https://github.com/MacRimi/ProxMenux/pull/720), aportado por [@danibauti94](https://github.com/danibauti94)): mantiene los ventiladores de un Dell PowerEdge a un ciclo de trabajo bajo mientras las CPU están frías y devuelve el control al perfil de Dell por encima de una temperatura definida, a través del iDRAC por la red. Funciona en iDRAC 6, 7 y 8, y en iDRAC 9 hasta el firmware 3.30.30.30.
- **Jellystat y Tunarr se incorporan al catálogo** ([PR #698](https://github.com/MacRimi/ProxMenux/pull/698), aportado por [@jcastro](https://github.com/jcastro)): estadísticas de Jellyfin con su propio PostgreSQL, y canales de TV construidos a partir de una biblioteca de Plex, Jellyfin o Emby.
- **Kutt, Joplin Server y Shlink se incorporan al catálogo** ([PR #699](https://github.com/MacRimi/ProxMenux/pull/699) y [PR #700](https://github.com/MacRimi/ProxMenux/pull/700), aportado por [@jcastro](https://github.com/jcastro)): dos acortadores de URL, Kutt con un aviso de que su inicio de sesión necesita HTTPS y Shlink con su clave de API mostrada tras la instalación, y el servidor de sincronización de notas de Joplin con PostgreSQL.
- **OpenProject se incorpora al catálogo** ([PR #701](https://github.com/MacRimi/ProxMenux/pull/701), aportado por [@jcastro](https://github.com/jcastro)): planificación de proyectos con tareas, tableros y diagramas de Gantt, una contraseña de administrador generada en la instalación, y su base de datos, su caché y su servicio de correo accesibles solo dentro del contenedor.
- **Paperclip se incorpora al catálogo** ([PR #578](https://github.com/MacRimi/ProxMenux/pull/578), aportado por [@jcastro](https://github.com/jcastro)): la imagen oficial con su PostgreSQL integrado en un LXC sin privilegios, los datos en `/paperclip`, configuración con autenticación, una URL de instancia automática y claves de API de proveedores opcionales. Las migraciones de la base de datos se aplican solas durante una actualización.
- **Movistar / O2 Cloud WebDAV Proxy se incorpora al catálogo**: abre Movistar Cloud y O2 Cloud a clientes WebDAV y herramientas de backup, con un panel web para vincular la cuenta mediante su flujo por SMS, WebDAV con autenticación y una contraseña generada, y las credenciales de la cuenta guardadas cifradas en un volumen propio.
- **Authelia se incorpora al catálogo** ([PR #581](https://github.com/MacRimi/ProxMenux/pull/581), aportado por [@jcastro](https://github.com/jcastro)): inicio de sesión único y autenticación multifactor en un LXC sin privilegios, con su configuración y su base de datos SQLite en un volumen propio, una contraseña de administrador y secretos generados, y la URL del portal y el dominio de las cookies preguntados durante la instalación.
- **AirDC++ Web Client se incorpora al catálogo** ([PR #584](https://github.com/MacRimi/ProxMenux/pull/584), aportado por [@jcastro](https://github.com/jcastro)): uso compartido de archivos por Direct Connect con interfaz web, su configuración en un volumen propio y las carpetas de descargas y de compartidos en volúmenes o directorios del host. Se conservan los puertos nativos de Direct Connect.
- **KitchenOwl, Krusader, Spoolman, Unbound y Z-Wave JS UI se incorporan al catálogo** ([PR #580](https://github.com/MacRimi/ProxMenux/pull/580), aportado por [@jcastro](https://github.com/jcastro)): el gestor de la compra y de recetas KitchenOwl como una pila de dos contenedores con una clave de firma generada, el gestor de archivos Krusader en el navegador con una contraseña generada, el registro de filamento Spoolman, el resolvedor DNS recursivo Unbound y Z-Wave JS UI con la autenticación activada y un controlador USB o serie opcional.
- **Trece aplicaciones de ArtCraft se incorporan al catálogo** ([PR #585](https://github.com/MacRimi/ProxMenux/pull/585), aportado por [@jcastro](https://github.com/jcastro)): CADCraft, DeckCraft, DesignCraft, EffectCraft, FigCraft, FilmCraft, GridCraft, LightCraft, PdfCraft, PhotoCraft, SoundCraft, VectorCraft y WordCraft, cada una la aplicación nativa de Linux transmitida al navegador, con sus ajustes en un volumen propio y los documentos en un volumen o en un directorio del host.
- **Nextcloud con MariaDB y Redis de LinuxServer** ([PR #590](https://github.com/MacRimi/ProxMenux/pull/590), aportado por [@jcastro](https://github.com/jcastro)): una aplicación nueva del catálogo con Nextcloud, MariaDB y Redis de LinuxServer en tres contenedores. Se instala sola con un administrador generado cuya contraseña se muestra al final de la instalación, y los archivos de los usuarios pueden ir a un directorio del host o de un NAS.
- **OpenCloud se incorpora al catálogo** ([PR #739](https://github.com/MacRimi/ProxMenux/pull/739), aportado por [@jcastro](https://github.com/jcastro), a partir de la receta de [@ajmasia](https://github.com/ajmasia)): sincronización y compartición de archivos con su propio proveedor de identidad, contraseña de administrador generada y HTTPS en el puerto 9200, con la configuración y los datos en volúmenes con backup.
- **Papyra se incorpora al catálogo**: notas en tarjetas al estilo de Keep, cada una un archivo Markdown en un volumen tuyo, con un asistente de configuración en la primera visita.
- **La imagen oficial de Cloudflare Tunnel se incorpora al catálogo**: `cloudflare/cloudflared` ejecuta el túnel con el token del panel de Cloudflare Zero Trust, junto a la imagen con interfaz web que ya se ofrecía.
- **Más aplicaciones** aportadas por [@jcastro](https://github.com/jcastro): Lastboard ([PR #609](https://github.com/MacRimi/ProxMenux/pull/609)); miniserve, Wizarr, Unmanic, Restreamer y Recyclarr ([PR #610](https://github.com/MacRimi/ProxMenux/pull/610)); Semaphore UI, YOURLS, Snipe-IT y listmonk ([PR #611](https://github.com/MacRimi/ProxMenux/pull/611)); Apache Guacamole, con su interfaz web, guacd y PostgreSQL en sus propios LXC ([PR #613](https://github.com/MacRimi/ProxMenux/pull/613)); GitLab Community Edition con una contraseña de root generada ([PR #614](https://github.com/MacRimi/ProxMenux/pull/614)); Ente Photos con su propio almacenamiento S3 ([PR #615](https://github.com/MacRimi/ProxMenux/pull/615)); Baserow ([PR #616](https://github.com/MacRimi/ProxMenux/pull/616)); StopLiga para UniFi ([PR #624](https://github.com/MacRimi/ProxMenux/pull/624)); macOS de Dockur ([PR #626](https://github.com/MacRimi/ProxMenux/pull/626)); y HolyArrs ([PR #650](https://github.com/MacRimi/ProxMenux/pull/650)).

## 🧭 Catálogo OCI — aplicaciones y sus fichas

- **Cada aplicación del catálogo tiene su propia ficha**: una descripción de lo que es, notas para el primer acceso y capturas oficiales, traducidas a los nueve idiomas. Todas las imágenes de una misma aplicación, de su proyecto o de LinuxServer.io, muestran el mismo texto y las mismas capturas, y la línea breve de la lista se mantiene como estaba.
- **Cada imagen de una aplicación lleva el nombre de su proyecto**: Plex, Jellyfin, Emby y Duplicati ya no añaden «Official», y 111 nombres siguen la grafía de su proyecto, como qBittorrent, FreshRSS, SABnzbd o WireGuard. Quién publica cada imagen, el propio proyecto o LinuxServer.io, aparece en la columna de origen.
- **Las aplicaciones llevan su logotipo oficial en color**: DeepSeek Harness, Swagger UI, phpMyAdmin, Directus y Opengist usan el logotipo en color de su proyecto, y los iconos SVG negros como Dgraph reciben su versión para el tema oscuro como cualquier otro icono negro.
- **Docker conserva su ballena azul**: la fuente de iconos sirve ahora la nueva marca monocroma de Docker en la dirección que usaba el Monitor, lo que dejaba Docker en negro y difícil de ver en el tema oscuro. El Monitor vuelve a mostrar el logotipo azul, también en los contenedores Docker ya registrados.
- **El logotipo de Tailscale se mantiene legible en el tema oscuro del Monitor**: como llama.cpp, Frigate, Portainer y Vaultwarden, cambia a su versión clara sobre un fondo oscuro.
- **Cada aplicación aparece bajo el nombre de su propia categoría**: algunas aplicaciones nombraban su categoría con sus propias palabras, como *Productivity* o *AI*, así que la pestaña Catálogo las mostraba en inglés y como categorías separadas. Ahora usan el nombre del catálogo, traducido a todos los idiomas.
- **Tdarr y Wizarr aparecen en la *Suite Arr***, la categoría en la que también las coloca Community Scripts.
- **La suite Arr describe lo que instala**: su entrada lista las aplicaciones que se pueden elegir, cada una en su propio LXC, y el Jellyfin, Plex o Emby opcional, con enlaces a la wiki de Servarr y a la página de pilas de ProxMenux.
- **La ficha de la Suite Arr describe toda la suite** en lugar de solo Prowlarr.
- **Las aplicaciones de IA arrancan con margen para trabajar**: Ollama, Open WebUI con Ollama, llama.cpp, LM Studio y Stable Diffusion WebUI reciben 8 GB y 4 núcleos; Hermes, OpenClaw, AnythingLLM, Open WebUI y Faster-Whisper reciben 4 GB. Los núcleos siguen a la RAM (uno por cada 2 GB, hasta 8), y un valor por defecto que el nodo no puede dar se reduce a lo que tiene, con un aviso.
- **Ollama y llama.cpp reciben una ventana de contexto acorde a su memoria**: se decide una vez elegida la GPU, según dónde va a residir el modelo (la RAM del contenedor, la memoria propia de la GPU o la memoria del sistema que mapea una GPU integrada AMD) y según el tamaño de su caché de contexto: 32k tokens en la CPU con 8 GB. La caché se comprime donde todos los modelos pueden cargar con ella, entera en la CPU y solo sus claves para llama.cpp en una GPU, y llama.cpp reparte un modelo entre la GPU y la CPU cuando no cabe. Al actualizar, a una instalación que aún tiene los valores por defecto anteriores se le ofrecen los nuevos una vez, sin recrear el contenedor; los valores que el usuario cambió se conservan.
- **llama.cpp funciona más rápido en GPU integradas y se instala con cualquier GPU**: con Vulkan usa flash attention y lotes más grandes, aproximadamente un 60 % más rápido en una Radeon Vega, y se mantiene estable cuando un modelo no puede usar flash attention. Una GPU integrada Intel recibe 12 GB, ya que su memoria sale del contenedor, y las imágenes Intel (SYCL) y AMD (ROCm) reciben el disco más grande que necesitan.
- **llama.cpp está listo para cargar modelos**: cada archivo GGUF guardado en `/models` aparece en su interfaz web y se carga al elegirlo. La instalación propone 4 núcleos de CPU, 8 GB de RAM y un volumen de 32 GB para los modelos, y su última pantalla muestra cómo descargar uno desde la consola del contenedor. Su tamaño de contexto se aplica ahora (8192 tokens en lugar del máximo del modelo), y con Intel/AMD (Vulkan) flash attention está desactivado, lo que evita que las GPU Radeon integradas como la 680M se reinicien en mitad de una respuesta.
- **El menú de aceleración ofrece lo que la GPU puede ejecutar, sin avisos sobre ROCm**: en una GPU AMD que ROCm no admite, como la gráfica Vega de un mini PC Ryzen, llama.cpp y Ollama la ofrecen con Vulkan, Frigate con VA-API e Immich para el vídeo, y la instalación ya no muestra un mensaje que dice que la imagen de ROCm no la admite. Probado con llama.cpp en un Ryzen 7 5700U, con la GPU haciendo el trabajo.
- **Las aplicaciones de ArtCraft pueden usar la GPU**: la instalación avanzada de las trece aplicaciones de ArtCraft ofrece una GPU Intel o AMD, y NVIDIA cuando el host tiene su driver y el NVIDIA Container Toolkit, como los demás escritorios Selkies del catálogo. Con ella, el escritorio, la aplicación y el stream de vídeo se ejecutan en la GPU en lugar de recurrir al renderizado por CPU. Probado con PhotoCraft en una Radeon 680M.
- **Copiar y pegar imágenes funciona en todos los escritorios Selkies**: las 106 aplicaciones transmitidas con Selkies, las de ArtCraft y los escritorios, navegadores y juegos de LinuxServer.io activan el portapapeles de imágenes, así que una imagen o un texto con formato copiados en el navegador se pegan en la aplicación. Un consejo indica que el portapapeles necesita HTTPS. Las aplicaciones instaladas lo reciben en su siguiente actualización desde el menú o el Monitor, que lo ofrece como ajuste recomendado.
- **Las aplicaciones de vídeo, foto y diseño proponen los recursos que necesitan**: la instalación predeterminada de FilmCraft, EffectCraft, LightCraft, Kdenlive, Shotcut, OpenShot, HandBrake, Blender, darktable y RawTherapee propone 6 núcleos y 8 GB de RAM; PhotoCraft, DesignCraft, GIMP, Krita y digiKam, 4 núcleos y 6 GB; las de dibujo, CAD y audio, 4 núcleos y 4 GB; y las de ofimática, 2 núcleos y 3 GB. Dibujan con la CPU, y en un nodo más pequeño la propuesta se reduce a lo que puede dar.
- **Krita, Microsoft Edge y Pelorus abren su escritorio por HTTPS en el puerto 3001**, la dirección que aceptan las imágenes actuales de Selkies.
- **Tailscale se mantiene en marcha**: la aplicación recibía un disco montado donde debería estar su dispositivo `/dev/net/tun`, así que `tailscaled` no podía arrancar y el contenedor se detenía una y otra vez. Ahora recibe el dispositivo del host, y el catálogo pasa como dispositivo, en lugar de como volumen, cualquier archivo Compose que enlace `/dev/net/tun`, `/dev/fuse` o `/dev/kvm`. Una instalación existente de Tailscale tiene que volver a instalarse para recibir el dispositivo.
- **Tailscale sigue arrancando después de configurar una subred**: para cambiar ajustes desde su interfaz web, Tailscale activa su cliente web, que ocupa el puerto 5252 en la dirección de Tailscale. La interfaz web en la LAN escuchaba en todas las direcciones de ese puerto, ya no podía arrancar y el contenedor se reiniciaba una y otra vez. Ahora escucha en la dirección de LAN del contenedor, y el reenvío IP se activa dentro del contenedor para que funcionen las rutas de subred. Las instalaciones existentes lo reciben con su siguiente actualización.
- **AdGuard Home se actualiza una vez configurado**: el asistente de configuración responde en el puerto 3000 y, una vez configurado AdGuard Home, la interfaz web pasa al puerto 80. La comprobación tras una actualización o un Modificar acepta ahora cualquiera de los dos puertos, así que una instalación configurada ya no se da como actualización fallida. Se aplica también a las instalaciones existentes.
- **AdGuard Home Sync se actualiza con su API desactivada**: la comprobación tras una actualización o una recuperación sigue a `API_PORT`, así que con la API desactivada (`API_PORT=0`) basta con que el contenedor siga en marcha, y con otro puerto se comprueba ese.
- **Stirling PDF se instala desde su registro oficial de GitHub** ([PR #600](https://github.com/MacRimi/ProxMenux/pull/600), aportado por [@jcastro](https://github.com/jcastro)): el registro que usaba dejó de servir la imagen, así que la instalación fallaba antes de crear ningún contenedor. Ahora usa `ghcr.io/stirling-tools/stirling-pdf`.
- **Vikunja mantiene la sesión de los usuarios tras un reinicio**: la instalación genera la clave que firma las sesiones, así que un reinicio del contenedor ya no cierra la sesión de todos. La instalación avanzada pregunta la URL pública que se usa tras un proxy inverso o un nombre personalizado, y Vikunja se prueba ahora en el laboratorio de ProxMenux.
- **netboot.xyz supera un primer arranque lento** ([PR #694](https://github.com/MacRimi/ProxMenux/pull/694), aportado por [@jcastro](https://github.com/jcastro)): espera a la red antes de descargar sus menús, se recupera de una versión de menú guardada que ya no existe y arranca igualmente su interfaz web y TFTP cuando no hay internet.

## 🖥️ Monitor — usuarios, perfiles e inicio de sesión

- **El propietario elige cómo se accede al Monitor**: hasta que alguien lo decide, el Monitor solo sirve su pantalla de primer arranque, y una instalación nueva pide el código de configuración que muestra el instalador (también en *Ajustes → Mostrar el código de configuración del Monitor*). Sin contraseña puede ser de solo lectura, en el que se ve pero no se ejecuta ni se cambia nada, o abierto, elegido conociendo el riesgo; al eliminar la contraseña se pregunta cuál de los dos pasa a ser. Una instalación que ya no tenía contraseña se queda como estaba.
- **Cada acción del Monitor se comprueba frente a su propio permiso**: ejecutar scripts y herramientas, controlar VM y LXC, gestionar backups, actualizar, abrir terminales y administrar se permiten petición a petición, y el ticket de un solo uso de un terminal, un script o una descarga lleva los permisos de quien lo pidió. Cada inicio de sesión mantiene el acceso que tiene hoy, y los perfiles de usuario se construyen sobre esto.
- **Varios usuarios, cada uno con un perfil**: en *Seguridad → Usuarios* un administrador añade usuarios locales, cada uno con su propia contraseña, autenticación de dos factores y avatar, y un perfil: Administrador, Operador con terminal, Operador sin terminal u Observador. La cuenta actual pasa a ser el primer administrador sin volver a iniciar sesión y conserva sus tokens de API; un token de API nunca hace más que su usuario, y el Monitor siempre mantiene un administrador. Un usuario también se puede desactivar y conservar: no puede iniciar sesión, y sus sesiones y tokens de API dejan de funcionar hasta que se vuelve a activar.
- **Cada perfil ve los botones que puede usar**: el control de VM y LXC, los backups, las actualizaciones, los scripts, los terminales y los ajustes del Monitor solo aparecen para los perfiles que los permiten, y un Observador lo ve todo sin que se le ofrezcan acciones. Todo lo que se rechaza para el perfil lo indica en el idioma del panel.
- **Un perfil personalizado elige áreas y acciones**: junto a los perfiles fijos, *Personalizado* elige las partes del panel que ve un usuario (General, Apps, Menux, VM y LXC, Nodo, Backup, Registros del sistema) y las acciones que puede hacer, y el Monitor rechaza el resto, también a sus tokens de API. Seguridad, Ajustes y la propia cuenta están siempre disponibles; la auditoría y la administración quedan para los administradores.
- **Las cuentas de OpenID Connect y de Proxmox VE también reciben un perfil**: cada sujeto de OpenID Connect permitido tiene un nombre y un perfil, e inicia sesión como él mismo, no como la cuenta local. Unas reglas dan un perfil a los usuarios y grupos de Proxmox VE (primero la regla del usuario, después la primera regla de uno de sus grupos); sin ninguna, Sys.Modify en `/` es Administrador y Sys.Audit, Observador, y guardar las reglas nunca quita la administración a quien las guarda.
- **Inicio de sesión con cuentas de Proxmox VE** ([issue #589](https://github.com/MacRimi/ProxMenux/issues/589), solicitado por [@LoganJFisher](https://github.com/LoganJFisher)): los usuarios y los realms de Proxmox VE, con su autenticación de dos factores, inician sesión en el Monitor, junto a su cuenta local o en lugar de ella. Una sesión abierta en la interfaz web de Proxmox VE inicia sesión también en el Monitor cuando ambos se abren por HTTPS en la misma dirección. Los usuarios con Sys.Modify en `/` obtienen acceso completo, y los que solo tienen Sys.Audit, acceso de solo lectura.
- **Inicio de sesión con OpenID Connect** ([PR #466](https://github.com/MacRimi/ProxMenux/pull/466), aportado por [@jcastro](https://github.com/jcastro), solicitado en la [issue #123](https://github.com/MacRimi/ProxMenux/issues/123)): con una contraseña local, *Seguridad → OpenID Connect* añade el inicio de sesión a través de un proveedor de identidad como Authentik, Keycloak o Pocket ID. Solo entran los usuarios del proveedor indicados por su sujeto, con acceso de administrador, y la contraseña local y su 2FA siguen funcionando. Un proveedor con un certificado de una CA privada se acepta una vez que esa CA se añade al host con `update-ca-certificates`.
- **Una contraseña nueva cierra las demás sesiones, y un registro de acceso indica quién hizo qué**: cambiar una contraseña, o que un administrador la establezca, cierra las demás sesiones de navegador de ese usuario, mientras sus tokens de API siguen funcionando. *Seguridad → Actividad de acceso* lista los inicios de sesión, los cambios en cuentas, perfiles y ajustes de inicio de sesión, y cada acción que un perfil rechazó, con la cuenta y la dirección; las contraseñas, los códigos y los tokens nunca se registran.
- **Las cuentas de Proxmox y de OpenID Connect pueden definir su avatar y su nombre visible**: se guardan en el Monitor para esa cuenta, solo decoran la cabecera, y su identidad y sus permisos siguen viniendo de donde inicia sesión.
- **La página de inicio de sesión marca la cuenta en uso**: cuando pueden iniciar sesión tanto las cuentas locales como las de Proxmox VE, la seleccionada se muestra en azul, y la página se titula simplemente *Inicio de sesión*.
- **Los cambios del perfil esperan a Editar**: el avatar solo se puede sustituir o eliminar después de pulsar *Editar*, y la tarjeta muestra lo que se puede cambiar con el mismo contraste que los demás ajustes.
- **La actividad de acceso se abre bajo demanda**: en *Seguridad*, la lista de inicios de sesión y cambios se queda plegada bajo su título y se lee al abrirla, así que la página ya no crece con cada inicio de sesión.
- **La página Seguridad se abre más rápido**: la tarjeta de Secure Gateway lee a la vez su estado, sus redes y sus almacenamientos, y toda la cabecera plegada de *Actividad de acceso* responde al puntero.
- **El archivo de claves de PBS y los backups del host solo se descargan con acceso de administrador**: un token de API con alcance de solo lectura sigue leyendo el Monitor, mientras que la clave de cifrado y los archivos de backup requieren un token de administrador completo o una sesión iniciada.
- **El archivo de claves de PBS se descarga con el inicio de sesión activado** ([issue #661](https://github.com/MacRimi/ProxMenux/issues/661), reportado por [@danibauti94](https://github.com/danibauti94)): *Descargar* en el panel del archivo de claves de PBS guarda `pbs-key.conf` cuando el Monitor pide contraseña, igual que se descargan los archivos de backup del host.

## 🖥️ Monitor — pestaña Catálogo

- **Una pestaña Catálogo reúne todo lo que ProxMenux puede instalar o ejecutar**: las aplicaciones OCI, Community Scripts, las máquinas virtuales de *Crear VM* y las herramientas de cada menú, con una búsqueda global (por nombre, categoría o editor, como LinuxServer.io), un carrusel aleatorio de destacadas y secciones que reflejan el menú. Cada elemento abre una ficha con lo que es, notas, capturas con su fuente, recursos y enlaces, y se ejecuta en el terminal del Monitor con los mismos diálogos que el menú. Los scripts mantenidos fuera de ProxMenux se marcan como de terceros. Como el menú OCI, la pestaña busca un catálogo de aplicaciones más reciente en segundo plano, como mucho cada seis horas, sin ralentizar la página. Su lista se prepara al arrancar el Monitor, y la lista de Community Scripts se renueva en segundo plano, así que la pestaña se abre al instante.
- **Una aplicación, una categoría en la pestaña Catálogo**: la misma aplicación de OCI y de Community Scripts se coloca en la categoría de su imagen OCI, y su ficha ofrece las demás fuentes en *También disponible* aunque sus nombres sean distintos (Crafty y Crafty Controller, Kiwix Serve y Kiwix…). Un script instalado conserva la categoría que le da Community Scripts.
- **Descargas es una categoría propia**: solo contiene clientes de descarga (qBittorrent, Transmission, SABnzbd, JDownloader…), y las aplicaciones de almacenamiento y de uso compartido aparecen en *Archivos y uso compartido*.
- **Las herramientas de Community Scripts solo contienen scripts de gestión del host**: un script del host archivado en otra categoría, como Scrutiny Collector en Monitorización y analítica, se coloca ahora con las aplicaciones de esa categoría en lugar de abrir una sección de herramientas propia.
- **Instalar desde la pestaña Catálogo crea el contenedor** ([issue #548](https://github.com/MacRimi/ProxMenux/issues/548), reportado por [@dodog](https://github.com/dodog)): una app u opción lanzada desde la pestaña Catálogo ya no pasa `BASH_ENV` a `pct` y `qm`, cuyo modo taint se negaba a ejecutar cualquier comando con ella, así que crear el contenedor o la VM fallaba con «Insecure $ENV{BASH_ENV}» en todos los hosts.
- **Los menús de VM se abren al instante desde el Catálogo**: *Crear VM para NAS*, *Crear VM con Windows* y *Crear VM con Linux* abren su menú en el terminal, como en la consola, sin mostrar antes su ficha.
- **Las fichas del Catálogo mantienen los enlaces largos dentro de la ventana**: una dirección de documentación larga se acorta en lugar de empujar la ficha hacia un lado, y un enlace de Community Scripts escrito sin su dirección web, como la documentación de ARR-Stack, abre su página de GitHub.
- **Todos los iconos negros de apps se ven en el tema oscuro**: los iconos dibujados como una marca negra, como AnythingLLM, LibreOffice, Umami o el logotipo de Apple de macOS, usan su versión clara en el tema oscuro, o se muestran invertidos cuando no la hay. El catálogo marca estos iconos, así que una aplicación nueva lo recibe con una actualización del catálogo, sin esperar a una actualización de ProxMenux.
- **Los logotipos de Community Scripts y los catálogos actualizados también siguen el tema oscuro**: los logotipos negros de Community Scripts, como Cockpit o AFFiNE, usan su versión clara, y el Monitor lee el catálogo que está usando el motor, así que un catálogo actualizado trae sus iconos sin una actualización de ProxMenux.
- **El logotipo de Hermes se ve en el tema oscuro**: como Frigate y llama.cpp, Hermes usa una versión clara de su logotipo cuando el Monitor está en el tema oscuro. Se aplica también a las instalaciones existentes.

## 🖥️ Monitor — VM y LXC

- **Los contenedores creados a partir de una imagen OCI son un tipo propio en el Monitor**: la lista de VM y LXC los muestra como «OCI» con su propio color, el filtro de tipo tiene una opción OCI, y la vista General y el resumen de VM y LXC los cuentan aparte de los demás LXC.
- **Una lista compacta de VM y LXC** ([PR #683](https://github.com/MacRimi/ProxMenux/pull/683), aportado por [@Vaso73](https://github.com/Vaso73)): cada invitado puede mostrarse como una fila con las columnas que elijas, reordenes, redimensiones y por las que ordenes, junto a las tarjetas habituales, con un filtro por tipo. Una fila o una tarjeta abre los detalles del invitado. En un móvil, la lista mantiene CPU, memoria y disco como iconos con sus barras, y las actualizaciones como una línea violeta.
- **Crea un LXC desde el Monitor** ([PR #706](https://github.com/MacRimi/ProxMenux/pull/706), aportado por [@Vaso73](https://github.com/Vaso73)): *Crear LXC* en VM y LXC recorre sistema, acceso, recursos (con puntos de montaje y hardware GPU, Coral, NPU o USB), red y revisión para crear un contenedor sin privilegios a partir de una plantilla oficial de Proxmox, descargando y verificando la plantilla cuando hace falta, con el mismo motor que el asistente de la consola. Se ofrece a los administradores. Mientras se crea, cada tarea de Proxmox (crear, preparar, arrancar) aparece con su estado, su tiempo, su registro en directo y los avisos que escribió Proxmox, y volver a abrir la página durante una creación sigue la misma operación. El anidamiento (nesting) está activado por defecto, como en la interfaz de Proxmox, ya que systemd 255 y posteriores lo necesitan; su interruptor está en el paso Sistema, junto al arranque con el host, el arranque tras la creación y la preparación del primer arranque, que explica lo que cambia. Una descarga muestra su progreso y la plantilla queda elegida al momento, igual que una que ya está en el almacenamiento, y *Crear LXC a partir de una plantilla* en la pestaña Catálogo abre el mismo asistente.
- **Los LXC creados a partir de una plantilla llevan las Notas de ProxMenux**: al terminar la creación, las Notas del contenedor en Proxmox muestran el logotipo de ProxMenux, la plantilla, la CPU, la RAM, el disco, los puntos de montaje, la red y el hardware, con las insignias de Docs, Code y Ko-fi, como ya hacen las VM y las aplicaciones OCI. Se aplica al asistente del Monitor y al menú de la consola, y las Notas que el usuario ya ha cambiado no se tocan.
- **Los LXC creados a partir de una plantilla llevan las etiquetas de ProxMenux**: `proxmenux`, `lxc` y la distribución de la plantilla, como `debian` o `alpine`, igual que las VM y las aplicaciones OCI llevan las suyas.
- **Elimina un LXC desde el Monitor** ([PR #708](https://github.com/MacRimi/ProxMenux/pull/708), aportado por [@Vaso73](https://github.com/Vaso73)): los administradores eliminan un LXC normal detenido después de escribir su ID, con las opciones de Proxmox para purgarlo de los trabajos y destruir los discos no referenciados. El diálogo explica qué impide una eliminación y ofrece desactivar la protección de Proxmox en un paso aparte, y solo informa del éxito cuando Proxmox confirma que el contenedor y su disco ya no existen.
- **Los registros de apps viajan con su contenedor** ([issue #665](https://github.com/MacRimi/ProxMenux/issues/665), reportado por [@macedot](https://github.com/macedot)): las apps registradas para un contenedor se guardan también dentro de él y en el clúster. Un contenedor restaurado con otro VMID, o en otro orden, recupera sus propias apps en lugar de las de ese VMID, y uno que migra las conserva en su nodo nuevo. Un contenedor cuyos registros pueden pertenecer a otro, por un backup hecho antes de esta versión, se marca como tal en `/api/vms`.
- **Sin falsos avisos de actualización OCI en el Monitor** ([PR #704](https://github.com/MacRimi/ProxMenux/pull/704), aportado por [@jcastro](https://github.com/jcastro)): una imagen publicada en formato Docker se guarda con otro digest, y el Monitor lo tomaba por una versión nueva. Ahora compara la imagen igual que lo hace el actualizador, por sus capas y su fecha de compilación, y sigue avisando de las recompilaciones reales que mantienen su número de versión.
- **Las actualizaciones programadas del sistema de los LXC solo terminan como completadas**: una programación guarda los destinos que se muestran en pantalla, y un contenedor cuyas aplicaciones no tienen método de actualización actualiza sus paquetes del sistema e informa de la ejecución como completada. Una aplicación elegida por su nombre cuyo método de actualización ya no existe se sigue notificando.
- **Las actualizaciones de Paperless y Tandoor aceptan los hosts que permite el usuario**: tras una actualización, la pila da por en marcha cualquier respuesta de la aplicación inferior a 500, como ya hacen los contenedores individuales, así que restringir los hosts permitidos en Proxmox ya no hace que la actualización espere y falle.
- **AdGuard Home muestra la misma dirección en todas partes**: la página Apps y la pestaña App leen el mismo registro, que ofrece la interfaz en el puerto 80 y la configuración inicial en el puerto 3000 solo mientras sigue pendiente.

## 🖥️ Monitor — Proxmox Backup Server

- **Un Proxmox Backup Server inicia sesión con sus propias cuentas**: en un PBS, las cuentas de Proxmox del Monitor son las de Proxmox Backup Server, con sus realms `pam` y `pbs`, su segundo factor, su sesión de la interfaz web en el puerto 8007 y sus usuarios para las reglas de perfil, y la página de inicio de sesión y Seguridad lo nombran.
- **Los perfiles de un Proxmox Backup Server eligen entre sus propias páginas**: un perfil personalizado en un PBS ofrece General, Datastores, Tareas y Registros del sistema con las acciones que se aplican allí (ejecutar herramientas, actualizar, terminales), y sus pestañas Datastores y Tareas siguen esas elecciones.
- **Un Proxmox Backup Server muestra su red y su hardware**: las pestañas Red y Hardware, con la nueva información del sistema, la memoria, PCI, USB y los discos, van detrás de Datastores y Tareas en un PBS, sin las herramientas de Proxmox VE como los instaladores de drivers de GPU, el cambio de modo de la GPU o el flujo de red de los invitados. Los perfiles personalizados las eligen como *Red y hardware*.
- **En un Proxmox Backup Server, el botón de actualización del Monitor de salud ejecuta la actualización de PBS**: refresca los repositorios que PBS ya tiene, muestra la actualización de paquetes para revisarla y nunca ejecuta los pasos de Proxmox VE.
- **La fecha estimada de llenado de un datastore de PBS nuevo indica «Aún no hay datos suficientes»** hasta que PBS tiene una tendencia a partir de la que estimar.
- **Las reglas de cuentas de Proxmox Backup Server empiezan por un usuario**: *Add rule* en un PBS crea una regla para un usuario, porque PBS no tiene grupos, y la pestaña Hardware ya no sugiere instalar los drivers de Coral TPU, que un PBS no ofrece.

## 🖥️ Monitor — rendimiento y salud

- **El Monitor lee el estado que Proxmox ya recopila** ([#687](https://github.com/MacRimi/ProxMenux/issues/687), reportado por [@matferna](https://github.com/matferna)): las listas de invitados y almacenamientos, los estados de los invitados y sus configuraciones salen directamente de los archivos que Proxmox mantiene en `/etc/pve`, en lugar de lanzar `pvesh`, `qm` y `pct` cada minuto. Un host en reposo pasa de aproximadamente el 9 % de un núcleo de CPU al 2,5 %, desaparecen los picos de carga de cada minuto, el uso de disco de las VM se lee cada 5 minutos y solo de las VM con el agente invitado activado, así que una VM con `agent: 0` ya no deja un error `qga command failed` en el journal ([#730](https://github.com/MacRimi/ProxMenux/issues/730), reportado por [@Epic-Gamer2002](https://github.com/Epic-Gamer2002)), y los datos de los gráficos solo se preparan mientras alguien usa el Monitor. Un nodo que aún no tiene invitados los lee de la misma forma (gracias a [@itasli](https://github.com/itasli)). Los primeros minutos tras arrancar el Monitor también son ligeros: los comandos dentro de los contenedores se ejecutan sin lanzar `pct`, cada almacenamiento de backup se lee una vez para todos los invitados, y el estado del almacenamiento se comparte entre contenedores. En un host con 57 invitados, el arranque pasó de unos 330 segundos de CPU a 34.
- **La vista General sigue al host en directo**: mientras está abierta, la CPU y la memoria se refrescan cada 2 segundos, con la CPU medida en ese intervalo, y los invitados y la red cada 10 segundos, el ritmo al que Proxmox actualiza el estado de los invitados. La lista de VM y LXC sigue los mismos 10 segundos, y estos refrescos se pausan mientras la pestaña del navegador está oculta.
- **El Monitor lee la CPU, la memoria y la temperatura una sola vez para todo**: el panel, las comprobaciones de salud, la exportación de Prometheus y el historial de temperatura toman la lectura del muestreador de constantes vitales en lugar de leer el host cada uno por su cuenta. Las comprobaciones de salud ya no lanzan `sensors` ni toman una muestra de CPU propia, y las alertas de CPU, memoria y temperatura altas siguen el tiempo que cubren las lecturas, así que saltan igual esté o no abierto el Monitor. La alerta de temperatura salta ahora tras tres minutos por encima de 80 °C solo con el muestreador.
- **Se puede cambiar cada cuánto lee el Monitor el host** ([PR #721](https://github.com/MacRimi/ProxMenux/pull/721), aportado por [@gskbyte](https://github.com/gskbyte)): *Umbrales del monitor de salud* tiene una sección para los intervalos entre lecturas de la CPU, la temperatura y la memoria, así que un host pequeño o con refrigeración pasiva puede leer con menos frecuencia. Los cambios se aplican al momento, y cada alerta de salud sigue necesitando lecturas sostenidas durante toda su ventana.
- **Descartar funciona en un almacenamiento no disponible y en el uso de RAM y swap**: en el Monitor de salud, descartar estas alertas las silencia ahora durante el tiempo elegido, igual que cualquier otra alerta descartable.
- **Un recurso de red montado en solo lectura a propósito está sano**: un montaje NFS o CIFS cuyo almacenamiento de Proxmox, entrada de `/etc/fstab`, unidad de montaje de systemd o punto de montaje del contenedor (`ro=1`) pide solo lectura aparece como accesible y de solo lectura, sin aviso. El aviso se mantiene para un montaje que está en solo lectura mientras su configuración pide lectura y escritura.
- **Temperatura de GPU NVIDIA con decimales** ([issue #659](https://github.com/MacRimi/ProxMenux/issues/659), reportado por [@MacAre](https://github.com/MacAre)): los drivers que informan de la temperatura con decimales, como `70.57 C`, la muestran en el Monitor y en su API en lugar de un valor vacío.
- **El desgaste de los SSD se lee del propio disco** ([PR #677](https://github.com/MacRimi/ProxMenux/pull/677), aportado por [@jcastro](https://github.com/jcastro), reportado en la [issue #646](https://github.com/MacRimi/ProxMenux/issues/646) por [@yimgame](https://github.com/yimgame)): en los SSD SATA cuyo atributo 230 cuenta hacia arriba o hacia abajo según el firmware, como WD Green y WD Red, el Monitor lee en su lugar la estadística estándar de resistencia ATA, así que un disco nuevo ya no muestra un 0 % de vida restante. Un disco NVMe en una caja USB conserva su barra de desgaste.
- **Se reconoce un Lynis instalado desde un paquete** ([issue #675](https://github.com/MacRimi/ProxMenux/issues/675), reportado por [@ottnorml](https://github.com/ottnorml)): el menú de Lynis, la página Seguridad y Audit & Report encuentran un Lynis del paquete de Debian o del repositorio APT de CISOfy en `/usr/sbin`, y ejecutan su auditoría. ProxMenux actualiza y elimina solo la copia que instala; un Lynis instalado de otra forma se actualiza y se elimina de la misma forma en que se instaló.
- **Se conserva el informe de la última auditoría de Lynis**: la página Seguridad, Audit & Report y el menú de Lynis leen la versión de Lynis de su script sin ejecutar Lynis, así que `/var/log/lynis-report.dat` conserva la última auditoría con su índice de hardening y su fecha.
- **Un certificado personalizado renovado se usa sin reiniciar** ([issue #307](https://github.com/MacRimi/ProxMenux/issues/307), reportado por [@peterurbanec](https://github.com/peterurbanec)): HTTPS con un certificado personalizado sigue ahora sus archivos igual que lo hace la opción del certificado de Proxmox. Cuando Proxmox ACME, certbot o cualquier otra herramienta los renueva, la siguiente conexión recibe el certificado nuevo.

## 🖥️ Monitor — interfaz

- **El Monitor usa toda la ventana**: todas las páginas ocupan todo el ancho de la pantalla. En un escritorio, la cabecera se integra en la página con las pestañas en un bloque que se queda arriba, y hacer clic en cualquier parte de la cabecera abre el Monitor de salud. En un móvil, la barra de pestañas ocupa toda la pantalla. En ambos, la barra de pestañas se oculta al desplazarse hacia abajo y vuelve al desplazarse hacia arriba, sin parpadear con los movimientos pequeños. Las esquinas son un poco menos redondeadas en todo el Monitor.
- **Todas las páginas caben en un móvil**: los contadores, las insignias y los nombres largos se ajustan o se acortan en pantallas estrechas en lugar de solaparse, el registro del sistema ya no se desplaza hacia los lados, los controles deslizantes de los umbrales mantienen sus valores separados, los títulos de las tarjetas son más pequeños, y los contadores se leen en singular cuando hay uno. Los botones de la ventana de VM y LXC caben en una fila, con sus nombres al pasar el puntero.
- **Las listas caben en los móviles**: los montajes remotos muestran su ruta completa en una línea propia con las insignias debajo, las supresiones activas colocan la alerta bajo su insignia y su botón, y la lista de backups de una VM o un CT ajusta sus botones y ofrece *Eliminar los seleccionados* solo cuando hay backups.
- **El terminal en los móviles usa toda su altura y funciona en horizontal**: vuelve a ocupar el 60 % de la pantalla en lugar de 24 filas, y girar el teléfono conserva la sesión abierta en lugar de dejar el terminal en blanco. En vertical muestra una indicación para girar el teléfono y ver los menús de ProxMenux completos; en horizontal, el terminal se ajusta a la pantalla y la cabecera del panel se desplaza fuera de la vista en lugar de tapar la mitad.
- **El aviso de instalación en Android indica lo que es posible**: Chrome instala el Monitor como aplicación solo por HTTPS con un certificado válido. Por HTTP sin cifrar, el aviso lo explica, enlaza a la configuración de HTTPS y muestra cómo añadir un acceso directo, y por HTTPS nombra la entrada de menú que muestra Chrome, *Instalar aplicación*.
- **Los diálogos de bienvenida se abren de uno en uno y se cierran al primer toque**: la visita de bienvenida, las notas de la versión y el aviso de instalación se abrían juntos, uno encima de otro, y el aviso de instalación no se podía tocar mientras había un diálogo abierto. Ahora cada uno espera a que se cierre el anterior.
- **El Monitor conserva su icono en la pantalla de inicio de un iPhone por HTTPS**: con el certificado propio de Proxmox, como cuando el Monitor se abre por IP, iOS no podía descargar el icono al añadir el Monitor a la pantalla de inicio. El icono viene ahora dentro de la página.
- **Los gráficos terminan en su eje de tiempo**: los gráficos de CPU, memoria y red de la vista General y de la página de red, y las métricas de las VM y los contenedores, se cierran justo debajo de sus horas.
- **Los bridges y las interfaces de VM y LXC comparten una lista**: en la página de red, *Interfaces virtuales* muestra cada una en una sola línea con su estado, enlace, dirección, velocidad y tráfico desde el arranque, con filtro por tipo y estado y búsqueda, mientras las interfaces físicas mantienen sus tarjetas. Como en la lista de VM y LXC, *Expandir todo* muestra cada interfaz como una tarjeta completa y *Contraer todo* vuelve a la lista; el navegador recuerda la elección.
- **Open vSwitch en la página de red** ([PR #595](https://github.com/MacRimi/ProxMenux/pull/595), aportado por [@jcastro](https://github.com/jcastro), solicitado en la [issue #499](https://github.com/MacRimi/ProxMenux/issues/499)): los bridges, bonds y puertos VLAN internos de OVS aparecen con sus etiquetas, y cada VM o CT aparece en su bridge OVS, también detrás del firewall de Proxmox. Los bridges de Linux se muestran como antes.
- **Un flujo de red más compacto que se puede plegar**: el diagrama *Flujo de red* dibuja nodos más pequeños y usa todo el ancho, de modo que un host con muchos contenedores necesita la mitad de altura, y un bridge con pocos invitados, como un stack, ocupa una sola fila. Al pulsar su cabecera se pliega, y el navegador lo recuerda.
- **La información del sistema muestra el procesador y la placa de un vistazo**: en la página de hardware, la CPU se dibuja como un chip por socket con sus núcleos e hilos, junto a sus cachés L1, L2 y L3, su rango de frecuencias y la virtualización; la ficha de la placa lleva un esquema con sus sockets y módulos de memoria, la versión de la BIOS y su antigüedad. En un móvil, la CPU se lee como cifras y el esquema se omite.
- **Las reglas de firewall desactivadas se muestran como desactivadas**: una regla desactivada en Proxmox aparece atenuada con su dirección y su acción, fuera de los recuentos de aceptar, descartar y rechazar y de los puertos cubiertos, y mantiene su lugar cuando se edita o se elimina otra regla. Al editarla se mantiene desactivada.
- **Los procesos que más memoria usan se ordenan por la memoria que usa cada uno**, así que dos procesos con el mismo porcentaje redondeado aparecen en su orden real.
- **Eliminar un trabajo de backup del host vinculado a un trabajo de Proxmox indica lo que pasa**: el trabajo de Proxmox sigue haciendo backup de sus invitados sin ese backup del host. El selector de USB indica que hay que pulsar Recargar para volver a buscar unidades.
- **Secure Gateway instala Tailscale una vez que el contenedor tiene conexión**: el despliegue espera hasta que responden todos los repositorios de Alpine antes de instalar, así que un contenedor cuyo DNS no está listo justo después de arrancar ya no falla con *package installation failed*. Si aun así no puede instalar, el asistente indica por qué y elimina el contenedor a medio crear, de modo que un reintento empieza desde cero.
- **Un panel de consola en la propia pantalla del nodo** ([PR #472](https://github.com/MacRimi/ProxMenux/pull/472), aportado por [@phyrexia](https://github.com/phyrexia)): `proxmenux-console`, ejecutado como root en el monitor del nodo o por SSH, muestra una vista de texto de solo lectura del nodo y del clúster: CPU, memoria, red y disco con gráficos en directo y de 60 minutos, quórum, los invitados que más CPU y memoria usan y la tabla de invitados, en el idioma definido en ProxMenux. El Monitor lo alimenta a partir del estado que Proxmox mantiene en `/etc/pve`, solo mientras hay una consola abierta.
- **Los tamaños de disco y las tarjetas SD se leen bien sea cual sea el idioma del host** ([PR #636](https://github.com/MacRimi/ProxMenux/pull/636), aportado por [@domotick](https://github.com/domotick), reportado en la [issue #548](https://github.com/MacRimi/ProxMenux/issues/548) por [@dodog](https://github.com/dodog)): el Monitor ejecuta sus comandos del sistema con la configuración regional C, así que un host en francés o en eslovaco ya no muestra un disco como una tarjeta SD con 0 MB, y las tarjetas SD se nombran como tales.
- **La guía de integraciones se abre en el idioma del Monitor** ([PR #642](https://github.com/MacRimi/ProxMenux/pull/642), aportado por [@domotick](https://github.com/domotick)).

## 📝 Log2RAM

- **El journal se mantiene protegido hasta que está en disco** ([PR #579](https://github.com/MacRimi/ProxMenux/pull/579), aportado por [@f3rs3n](https://github.com/f3rs3n)): tras instalar o actualizar, Log2RAM sigue rotando el journal antes de cada sincronización hasta que el auxiliar de arranque lo ha movido a disco, y un movimiento que falla impide que Log2RAM arranque. Las instalaciones hechas con la 1.2.8 reciben la corrección cuando la post-instalación actualiza Log2RAM.

## 💻 Máquinas virtuales y LXC

- **Crea un LXC sencillo desde la consola** ([PR #671](https://github.com/MacRimi/ProxMenux/pull/671), aportado por [@Vaso73](https://github.com/Vaso73)): *Crear LXC a partir de una plantilla*, en *Crear VM y LXC a partir de una plantilla o script* del menú principal y en la pestaña Catálogo, recorre sistema, acceso, recursos, red y DNS, puntos de montaje y hardware (GPU Intel, AMD y NVIDIA, Coral, NPU y USB) con el mismo tratamiento de dispositivos que OCI manager Apps, y después muestra todo el plan en una sola revisión desde la que se crea el contenedor o se edita cualquier paso. Una plantilla descargada durante el asistente se usa al momento, y solo se ofrecen plantillas de sistema, nunca archivos de imágenes OCI o Docker.
- **GPU completas y dispositivos USB que sobreviven a un reinicio en los LXC nuevos**: una GPU Intel o AMD se pasa con sus nodos de tarjeta y de renderizado, más `/dev/kfd` en AMD, como hace *Añadir GPU a un LXC*. Los dispositivos USB (SAI, dongles Zigbee o Bluetooth, adaptadores serie, Coral USB) se pasan por su identidad, como en OCI manager Apps, así que el contenedor sigue arrancando cuando el kernel los vuelve a numerar y se reinicia cuando se vuelve a conectar uno. Un dispositivo retenido así por otro contenedor bloquea solo ese dispositivo, no el resto.
- **Versiones actuales de Linux y siete distribuciones nuevas**: el creador de VM Linux ofrece Ubuntu 26.10 y 26.04 LTS, Fedora 45, Rocky Linux 10, Linux Mint 22.3 con Cinnamon o Xfce, openSUSE Leap 16, Alpine 3.24, Kali 2026.3 y Manjaro 26.1, y añade AlmaLinux, CentOS Stream, Oracle Linux, Pop!_OS, Zorin OS, CachyOS y NixOS. Ubuntu 20.04 y 25.10 y Debian 11, sin soporte, salen de la lista.
- **La VM de ZimaOS pregunta qué versión instalar**: se listan las versiones recientes de ZimaOS, marcadas como estables o beta, con la estable más reciente seleccionada. ZimaOS publica sus betas como versiones normales, así que la imagen descargada ya no es una beta por defecto.

## 🔌 Hardware

- **Comparte un dispositivo USB con otra máquina por SSH** ([PR #468](https://github.com/MacRimi/ProxMenux/pull/468), aportado por [@jcastro](https://github.com/jcastro), solicitado en la [issue #350](https://github.com/MacRimi/ProxMenux/issues/350)): desde *Hardware: GPU y Coral-TPU → USB/IP mediante SSH*, un host comparte un dispositivo seleccionado, como un dongle Zigbee o Z-Wave, una impresora o un adaptador Bluetooth, y una VM o una máquina Linux lo conecta a través de SSH. Se vuelve a conectar solo tras un corte de red o cuando el dispositivo se desconecta y se vuelve a conectar. Los clientes usan una cuenta dedicada limitada a USB/IP, nunca las claves de root del clúster, y solo se pueden importar los dispositivos seleccionados. No se ofrecen los hubs, el almacenamiento USB ni los adaptadores de red USB.

## 💾 Backups

- **«Ejecutar» en un trabajo de backup programado de VM/CT ya no se detiene a los 25 segundos** ([issue #588](https://github.com/MacRimi/ProxMenux/issues/588), reportado por [@pixelido](https://github.com/pixelido)): el backup se ejecuta como una tarea propia de Proxmox, separada del Monitor, y el Monitor la sigue por su ID de tarea mientras continúa, dure lo que dure. Un backup de una sola VM o CT de más de diez segundos ya no se da por fallido mientras sigue en marcha.
- **Los backups locales del host siguen todas las reglas de retención** ([PR #681](https://github.com/MacRimi/ProxMenux/pull/681), aportado por [@f3rs3n](https://github.com/f3rs3n)): un backup programado del host en una carpeta local aplica ahora las reglas horarias, diarias, semanales, mensuales y anuales heredadas de su trabajo de Proxmox, igual que hace vzdump, junto con keep-last. Los archivos conservados por una política solo de calendario se purgan en el siguiente backup correcto.

## 🟢 NVIDIA

- **El instalador reconoce las GPU listadas con sus ID de subsistema** ([PR #593](https://github.com/MacRimi/ProxMenux/pull/593), aportado por [@jcastro](https://github.com/jcastro), reportado en la [issue #592](https://github.com/MacRimi/ProxMenux/issues/592) por [@SystemIdleProcess](https://github.com/SystemIdleProcess)): tarjetas como la T400 y la T1000 aparecen en la tabla de NVIDIA con varios ID en una celda, así que el instalador decía que ninguna versión las admitía mientras ProxMenux Monitor anunciaba una actualización. Ahora se leen a partir del identificador de cada fila, y se reconstruye la lista de GPU compatibles que guarda cada host.
- **ProxMenux Monitor anuncia el driver que recomienda el instalador**: la actualización que se muestra en la pestaña Hardware y en las notificaciones la calcula ahora el propio instalador de NVIDIA, con sus comprobaciones del kernel en uso, las ramas mantenidas por NVIDIA, las GPU del host y el parche de NVENC. El Monitor ya no anuncia una versión que el instalador no ofrecería.

## 🧭 Menú principal

- **El menú se abre al instante, con o sin internet** ([#684](https://github.com/MacRimi/ProxMenux/issues/684), reportado por [@uppsju](https://github.com/uppsju)): la comprobación de una nueva versión de ProxMenux espera a GitHub como mucho un segundo, así que una versión nueva se sigue ofreciendo al abrir el menú, y sin internet el menú se abre al momento con la versión leída en un arranque anterior. `menu -o` (o `--offline`) omite la comprobación por completo.

## 🦾 ARM64

- **ProxMenux Monitor funciona en hosts ARM64** ([PR #617](https://github.com/MacRimi/ProxMenux/pull/617), aportado por [@domotick](https://github.com/domotick), solicitado en la [issue #548](https://github.com/MacRimi/ProxMenux/issues/548)): cada versión publica una AppImage nativa para ARM64 junto a la de x86_64, y el instalador descarga la que corresponde al host.
- **Compilación nativa en ARM64** ([PR #596](https://github.com/MacRimi/ProxMenux/pull/596), aportado por [@jcastro](https://github.com/jcastro)): ProxMenux Monitor se puede compilar en ARM64 con sus propias herramientas y un runtime de AppImage verificado, y los backups del host en ARM usan el Borg del sistema. La compilación para x86_64 no cambia.
- **La página de Hardware muestra la CPU y la placa en ARM** ([PR #621](https://github.com/MacRimi/ProxMenux/pull/621), aportado por [@domotick](https://github.com/domotick)): las placas sin DMI, como la Raspberry Pi, toman el modelo del device tree.
- **PXVIRT conserva sus propios repositorios** ([PR #622](https://github.com/MacRimi/ProxMenux/pull/622) y [PR #628](https://github.com/MacRimi/ProxMenux/pull/628), aportado por [@domotick](https://github.com/domotick)): la post-instalación y la comprobación de repositorios reconocen esta adaptación de Proxmox VE a ARM, también cuando la API de Proxmox no responde, y dejan sus fuentes APT sin cambios en lugar de pasarlas a las oficiales.
- **Actualizar PVE 8 a PVE 9 explica la actualización en PXVIRT** ([PR #643](https://github.com/MacRimi/ProxMenux/pull/643), aportado por [@domotick](https://github.com/domotick)): el asistente sigue la actualización oficial de Proxmox VE, así que en PXVIRT muestra en su lugar cómo actualizar: una actualización de Debian de bookworm a trixie, con la fuente de Lierfang también pasada a trixie.
- **A un host ARM solo se le ofrece lo que funciona en ARM** ([issue #548](https://github.com/MacRimi/ProxMenux/issues/548)): la pestaña Catálogo del Monitor, la búsqueda del menú, el menú de Community Scripts y el menú OCI listan solo las aplicaciones y los scripts que declaran compatibilidad con ARM, así que no se ofrece nada que fallaría al instalarse. Un host amd64 mantiene el catálogo completo.

## 🔔 Notificaciones

- **Tarjetas enriquecidas de Telegram** ([PR #705](https://github.com/MacRimi/ProxMenux/pull/705), aportado por [@devil1210](https://github.com/devil1210)): una nueva opción de Telegram, desactivada por defecto, envía cada alerta como una tarjeta nativa con una tabla de resumen y secciones desplegables, como los invitados de un backup con su resultado, tamaño y tiempo, o los eventos del resumen diario por categoría. Cuando no se puede enviar una tarjeta, se envía en su lugar el mensaje habitual.
- **Un tema de Telegram para cada categoría** ([PR #744](https://github.com/MacRimi/ProxMenux/pull/744), aportado por [@ilopmar](https://github.com/ilopmar)): en un supergrupo con temas, cada categoría de notificación puede ir a su propio tema, como Backups o Seguridad. Una categoría sin tema propio usa el *ID de tema predeterminado*.
- **Mensajes ricos en Apprise**: el canal Apprise tiene el interruptor *Mensajes ricos* de los demás canales, de modo que las notificaciones llegan a Matrix y al resto de servicios de Apprise con los emojis de su categoría.
- **Las notificaciones agrupadas indican lo que ha pasado**: cuando llegan en menos de un minuto varios eventos del mismo tipo, como actualizaciones OCI o backups que empiezan, el resumen nombra el tipo de evento en el idioma de las notificaciones y lista cada evento adicional por su aplicación y su contenedor, o por los invitados del backup.
- **Las exclusiones de almacenamiento remoto cubren también sus montajes**: un almacenamiento excluido en *Exclusiones de almacenamiento remoto* ya no genera la alerta de montaje obsoleto, ni su mensaje *Resuelto*, cuando su servidor se desconecta. Se aplica al montaje del almacenamiento en el host y al mismo recurso compartido montado dentro de un contenedor, como un PBS en un LXC que guarda su datastore en ese recurso.
- **Un reinicio de Corosync no se notifica como un fallo del nodo** ([issue #605](https://github.com/MacRimi/ProxMenux/issues/605), reportado por [@Joshua1264](https://github.com/Joshua1264)): un nodo que sale del clúster se notifica cuando sigue fuera pasados 60 segundos. Si vuelve antes, como durante una actualización de paquetes, un aviso nombra el nodo y el tiempo que estuvo fuera, enviado cuando *Nodo del clúster reconectado* está activado. Indica que Corosync se detuvo y se volvió a arrancar solo cuando el nodo anunció esa parada; si no, indica que el nodo perdió el contacto con el clúster. Las palabras de relleno como *lost* o *unknown* ya no se muestran como nombres de nodo, y los nodos que ve un nodo tras reiniciar su propio Corosync no se notifican como reconectados.
- **Todas las notificaciones respetan las categorías de notificación**: los interruptores de categoría y de evento de cada canal se aplican ahora a todas las rutas, no solo a los eventos en cola. Cubren las notificaciones de scripts y de la API, el modo de la GPU y los resultados de las pruebas SMART, las recuperaciones (enviadas solo a los canales que aceptan la alerta original), cada categoría de un resumen de salud y las filas retenidas para el resumen diario o las horas de silencio. Desactivar las notificaciones detiene también los avisos de apagado y reinicio. Las notificaciones de scripts y de la API sin un evento propio tienen un interruptor en **Sistema**.
- **Una IA local dispone de más tiempo para responder**: con Ollama o un servidor compatible con OpenAI en la dirección propia del usuario, el Monitor espera hasta 60 segundos a que la IA reescriba y traduzca una notificación, en lugar de 25. Los correos largos del sistema, como un correo devuelto o un aviso de smartd, llegan ahora al idioma de la IA en hardware más lento. Los proveedores en la nube mantienen el límite de 25 segundos.
- **La IA sabe cada cuánto se repite un error**: el contexto que se pasa a la IA vuelve a incluir cuántas veces ha ocurrido un error y con qué frecuencia vuelve.
- **Los modelos actuales de Groq y OpenRouter, primero** ([PR #594](https://github.com/MacRimi/ProxMenux/pull/594), aportado por [@jcastro](https://github.com/jcastro)): Groq lista GPT-OSS y Qwen antes que las familias más antiguas, y se han quitado de la lista dos modelos gratuitos de OpenRouter que ya no se sirven.
- **Las horas se mantienen enteras en el correo del resumen** ([issue #669](https://github.com/MacRimi/ProxMenux/issues/669), reportado por [@christiannieveslauz](https://github.com/christiannieveslauz)): el correo HTML del resumen diario y del resumen de las horas de silencio mantiene una línea como `• 14:47  2 app updates available` en una sola fila en lugar de partirla en la hora. Las horas y las direcciones tampoco se toman como etiquetas.
- **Los avisos de seguridad del monitor de salud no se notifican como inicios de sesión fallidos** ([issue #733](https://github.com/MacRimi/ProxMenux/issues/733), reportado por [@Carbanog](https://github.com/Carbanog)): un certificado a punto de caducar, mucho tiempo encendido sin actualizar, muchos inicios de sesión fallidos en un día o bloqueos de Fail2Ban llegan como un nuevo problema de salud con su motivo, en lugar de un fallo de autenticación con la IP de origen, el usuario y el servicio vacíos.
- **El contenedor de un evento de falta de memoria aparece en todas las notificaciones**: el monitor de salud lee el informe completo del kernel sobre un OOM, de modo que sus notificaciones también indican qué LXC alcanzó su límite de memoria, en lugar de un cgroup de memoria desconocido.

## 🧩 Community Scripts

- **Helper-Scripts pasa a ser Community Scripts**: el proyecto ha cambiado su nombre y su logotipo, y el menú principal, la búsqueda, los lanzadores que ejecutan sus scripts y ProxMenux Monitor muestran los nuevos. El menú de logotipos de fastfetch conserva el logotipo de Helper-Scripts como homenaje a tteck y añade el de Community Scripts. Las secciones del menú que agrupan scripts de otros proyectos se llaman ahora *Scripts externos*.

## 🌐 Traducciones

- **Ruso** (sugerido en la [issue #599](https://github.com/MacRimi/ProxMenux/issues/599) por [@Umnov91](https://github.com/Umnov91)): ProxMenux Monitor, sus notificaciones, los menús de la consola y la documentación están disponibles en ruso. Se puede elegir al instalar, en *Ajustes → Cambiar idioma* del menú, en el idioma de la interfaz del Monitor y en el sitio de la documentación.
- **El ruso mantiene un solo estilo** ([PR #630](https://github.com/MacRimi/ProxMenux/pull/630), [PR #631](https://github.com/MacRimi/ProxMenux/pull/631), [PR #632](https://github.com/MacRimi/ProxMenux/pull/632), [PR #633](https://github.com/MacRimi/ProxMenux/pull/633), [PR #634](https://github.com/MacRimi/ProxMenux/pull/634), [PR #635](https://github.com/MacRimi/ProxMenux/pull/635), [PR #644](https://github.com/MacRimi/ProxMenux/pull/644) y [PR #649](https://github.com/MacRimi/ProxMenux/pull/649), aportado por [@Umnov91](https://github.com/Umnov91)): el Monitor (6.612 textos), los menús de la consola y la documentación se han revisado con la forma de cortesía, la abreviatura ВМ, los nombres de los menús tal como los muestran los menús y las comillas «», y la guía de contribución tiene una sección de estilo para el ruso.
- **El portugués es portugués de Brasil en todas partes**: el Monitor y el sitio web, que mezclaban formas europeas y brasileñas (contentor y contêiner, ficheiro y arquivo, utilizador y usuário), usan ahora portugués de Brasil como el menú, y la documentación cita las etiquetas del Monitor tal como aparecen.
- **Eslovaco en ProxMenux Monitor** ([PR #576](https://github.com/MacRimi/ProxMenux/pull/576), aportado por [@dodog](https://github.com/dodog), revisado por [@Vaso73](https://github.com/Vaso73)): redacción más clara en varios textos del Monitor.
- **El eslovaco usa el tratamiento formal** ([PR #709](https://github.com/MacRimi/ProxMenux/pull/709), aportado por [@dodog](https://github.com/dodog), revisado por [@Vaso73](https://github.com/Vaso73)), con textos más claros en el asistente Crear LXC, el panel de consola, los ajustes de inicio de sesión y Secure Gateway ([PR #710](https://github.com/MacRimi/ProxMenux/pull/710), [PR #712](https://github.com/MacRimi/ProxMenux/pull/712) y [PR #717](https://github.com/MacRimi/ProxMenux/pull/717), aportado por [@Vaso73](https://github.com/Vaso73)), y revisiones en eslovaco del Monitor y del asistente de LXC sencillo ([PR #680](https://github.com/MacRimi/ProxMenux/pull/680), aportado por [@dodog](https://github.com/dodog), y [PR #692](https://github.com/MacRimi/ProxMenux/pull/692), aportado por [@Vaso73](https://github.com/Vaso73)).
- **Revisiones en francés e italiano de los textos nuevos del Monitor** ([PR #714](https://github.com/MacRimi/ProxMenux/pull/714), aportado por [@domotick](https://github.com/domotick), y [PR #711](https://github.com/MacRimi/ProxMenux/pull/711) y [PR #679](https://github.com/MacRimi/ProxMenux/pull/679), aportado por [@f3rs3n](https://github.com/f3rs3n)): el panel de consola, la lista compacta de VM/LXC y el asistente Crear LXC se leen con naturalidad en lugar de palabra por palabra.
- **El francés se lee con naturalidad** ([PR #618](https://github.com/MacRimi/ProxMenux/pull/618), aportado por [@domotick](https://github.com/domotick)): se han corregido en toda la traducción los errores de traducción automática y la tipografía francesa.
- **Traducciones automáticas de los menús de la consola**: las nuevas cadenas en ruso contienen solo el texto traducido, y todos los idiomas mantienen la mayúscula al inicio de una frase.

## 📚 Documentación y sitio web

- **La documentación sigue la interfaz actual** (aportado por [@MaEscalanteHe](https://github.com/MaEscalanteHe)): cada sección se ha comprobado frente a ProxMenux y se ha puesto al día ([PR #574](https://github.com/MacRimi/ProxMenux/pull/574), [PR #575](https://github.com/MacRimi/ProxMenux/pull/575), [PR #586](https://github.com/MacRimi/ProxMenux/pull/586), [PR #587](https://github.com/MacRimi/ProxMenux/pull/587), [PR #637](https://github.com/MacRimi/ProxMenux/pull/637), [PR #638](https://github.com/MacRimi/ProxMenux/pull/638), [PR #639](https://github.com/MacRimi/ProxMenux/pull/639), [PR #640](https://github.com/MacRimi/ProxMenux/pull/640), [PR #641](https://github.com/MacRimi/ProxMenux/pull/641) y [PR #652](https://github.com/MacRimi/ProxMenux/pull/652)), con páginas nuevas para los eventos de notificación ([PR #702](https://github.com/MacRimi/ProxMenux/pull/702)), las pilas de Compose personalizadas, tmpfs y los dispositivos USB por identidad ([PR #703](https://github.com/MacRimi/ProxMenux/pull/703)) y la pestaña Backup del Monitor ([PR #724](https://github.com/MacRimi/ProxMenux/pull/724)), y las páginas de OCI manager citando la redacción actual ([PR #725](https://github.com/MacRimi/ProxMenux/pull/725)).
- **Un sitio web al día** (aportado por [@MaEscalanteHe](https://github.com/MaEscalanteHe)): Next 16, TypeScript 7 y Node 26 ([PR #667](https://github.com/MacRimi/ProxMenux/pull/667)), Tailwind 4 ([PR #676](https://github.com/MacRimi/ProxMenux/pull/676)) y Mermaid 12 ([PR #670](https://github.com/MacRimi/ProxMenux/pull/670)), menos dependencias ([PR #557](https://github.com/MacRimi/ProxMenux/pull/557), [PR #673](https://github.com/MacRimi/ProxMenux/pull/673) y [PR #682](https://github.com/MacRimi/ProxMenux/pull/682)), el mapa del sitio, el índice de búsqueda y los enlaces internos reparados ([PR #685](https://github.com/MacRimi/ProxMenux/pull/685)) y pasos numerados con un espaciado uniforme ([PR #726](https://github.com/MacRimi/ProxMenux/pull/726)).
- **Páginas para crear un LXC a partir de una plantilla y para la pestaña Catálogo**: los pasos del asistente de LXC, lo que recibe el contenedor y cómo se elimina, y lo que ofrece el Catálogo, sus fichas y cómo se ejecuta cada elemento, con capturas. La insignia Docs de las Notas de estos LXC lleva a la página del LXC.

## 🙏 Agradecimientos

- **[@jcastro](https://github.com/jcastro)** — el inicio de sesión con OpenID Connect, USB/IP mediante SSH, Open vSwitch en la página de red, la compilación nativa en ARM64, las actualizaciones más rápidas que se recuperan solas, el mapeo de usuarios para los directorios del host, la elección de VMID en las pilas, el catálogo actualizado sin actualizar ProxMenux y decenas de aplicaciones nuevas en el catálogo.
- **[@Vaso73](https://github.com/Vaso73)** — los asistentes Crear LXC en la consola y en el Monitor, la eliminación de LXC, la lista compacta de VM y LXC, y las revisiones en eslovaco.
- **[@f3rs3n](https://github.com/f3rs3n)** — la protección del journal en Log2RAM, todas las reglas de retención en los backups locales del host y la traducción al italiano.
- **[@MaEscalanteHe](https://github.com/MaEscalanteHe)** — la documentación puesta al día con la interfaz, las páginas nuevas de la documentación y la actualización del sitio web.
- **[@domotick](https://github.com/domotick)** — ProxMenux Monitor en ARM64, la Raspberry Pi y PXVIRT, los tamaños de disco en cualquier idioma del host y la traducción al francés.
- **[@Umnov91](https://github.com/Umnov91)** — la traducción al ruso del Monitor, los menús y la documentación.
- **[@dodog](https://github.com/dodog)** — la traducción al eslovaco y los reportes sobre ARM que dieron inicio a su compatibilidad.
- **[@devil1210](https://github.com/devil1210)** — las tarjetas enriquecidas de Telegram, BookOrbit y Byparr.
- **[@danibauti94](https://github.com/danibauti94)** — TP-Link Omada Controller, Nutify y Dell iDRAC Fan Controller.
- **[@phyrexia](https://github.com/phyrexia)** — el panel de consola en la propia pantalla del nodo.
- **[@gskbyte](https://github.com/gskbyte)** — los intervalos de lectura del Monitor de salud.
- **Rajan Nagarajan, Liam Giannini y hackchang** — los reportes responsables de problemas de seguridad corregidos en esta versión.
- **[@matferna](https://github.com/matferna)**, **[@itasli](https://github.com/itasli)**, **[@ajmasia](https://github.com/ajmasia)** y **[@jarvislamejor](https://github.com/jarvislamejor)** — las mediciones y los diagnósticos detrás de un Monitor más ligero y de las correcciones de OCI para Proxmox VE 9.2.33.
- **Todos los que han reportado un problema o sugerido una aplicación**, citados junto a cada cambio.

## 2026-11-02

### Nueva versión ProxMenux v1.2.8

![ProxMenux 1.2.8](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_128.png)

ProxMenux 1.2.8 es una versión correctiva y breve, construida a partir de lo que los usuarios han reportado tras la 1.2.7. **OCI manager Apps** es lo que más avanza: archivos Compose con varios servicios, actualizaciones que conservan lo que cambias en Proxmox, una etiqueta VLAN para la interfaz de acceso y diecisiete aplicaciones nuevas. **Log2RAM 2.0** mantiene el journal y los registros de Proxmox en disco, y ProxMenux Monitor añade los detalles de los pools ZFS, las controladoras de almacenamiento y las actualizaciones de Proxmox que continúan al cerrar la sesión.

Un agradecimiento especial a [@Vaso73](https://github.com/Vaso73), [@f3rs3n](https://github.com/f3rs3n), [@jcastro](https://github.com/jcastro) y [@DrOwl](https://github.com/DrOwl) por sus contribuciones y revisiones, y a todos los que han reportado un problema o sugerido una aplicación.

---

## 📦 OCI manager Apps

- **Custom image instala archivos Compose con varios servicios** ([PR #550](https://github.com/MacRimi/ProxMenux/pull/550), aportado por [@jcastro](https://github.com/jcastro)): un LXC por servicio en una red privada, arrancados por orden de dependencias, como las aplicaciones multicontenedor del catálogo. Se conservan las referencias de imagen, los archivos de entorno, las dependencias, los datos compartidos y las tareas de un solo uso, y las actualizaciones, los backups, la recuperación tras una restauración y la eliminación funcionan sobre toda la pila.
- **Tus propias variables se quedan en el contenedor OCI.** Si añades o cambias una variable en las opciones del contenedor en Proxmox, se conserva: se guarda en el oci-compose de la aplicación y la actualización sigue adelante con ella, manual o programada, igual que en Docker. Funciona en aplicaciones sueltas y en cada miembro de una pila. Una variable que define la imagen y que hayas eliminado vuelve con el valor de la imagen.
- **Las actualizaciones conservan el resto de lo que cambias en Proxmox**: el comando de arranque, las opciones de red, el DNS, el nombre del host, las features, la protección, los tamaños de disco, los directorios del host añadidos y las líneas `lxc.*` siguen en el contenedor reconstruido, también en las actualizaciones programadas.
- **La interfaz de acceso admite una etiqueta VLAN** ([#565](https://github.com/MacRimi/ProxMenux/issues/565), pedida por [@xistoso](https://github.com/xistoso)): la instalación avanzada la pregunta junto a la dirección, y Modificar la cambia o la elimina en una aplicación de un contenedor. Con etiqueta, la aplicación se comprueba desde dentro de su contenedor, así que el host no necesita acceso a esa VLAN.
- **Ollama y llama.cpp funcionan en GPU integradas Intel y AMD**: un nuevo perfil Vulkan usa la GPU a través de su nodo de renderizado, y en las iGPU Radeon como la 680M y la 780M se ofrece el perfil ROCm como experimental.
- **Diecisiete aplicaciones nuevas.** Como pilas: Authentik ([PR #563](https://github.com/MacRimi/ProxMenux/pull/563)), TeslaMate ([PR #555](https://github.com/MacRimi/ProxMenux/pull/555)), Umami ([PR #541](https://github.com/MacRimi/ProxMenux/pull/541)) y Scanopy ([sugerida](https://github.com/MacRimi/ProxMenux/discussions/440) por [@gabglus](https://github.com/gabglus)), cuyo daemon escanea la red desde un LXC sin privilegios. Como contenedores únicos: Zigbee2MQTT ([PR #545](https://github.com/MacRimi/ProxMenux/pull/545)), con el adaptador como dispositivo USB opcional, Scrypted ([PR #546](https://github.com/MacRimi/ProxMenux/pull/546)), NetAlertX ([PR #547](https://github.com/MacRimi/ProxMenux/pull/547)), y Activepieces, Bytebase, Campfire, Chhoto URL, Ech0, Kopia, Metabase, OpenHabitTracker, Restic REST Server y Watcharr ([PR #538](https://github.com/MacRimi/ProxMenux/pull/538)). Todas menos Scanopy son aportaciones de [@jcastro](https://github.com/jcastro).
- **Las pilas nuevas reciben nombres de contenedor legibles** ([PR #555](https://github.com/MacRimi/ProxMenux/pull/555), aportado por [@jcastro](https://github.com/jcastro)), como `teslamate`, `teslamate-db` y `teslamate-grafana`.
- **La entrada de Ollama describe lo que ofrece la imagen** ([PR #566](https://github.com/MacRimi/ProxMenux/pull/566), aportado por [@jcastro](https://github.com/jcastro)): su API HTTP en el puerto 11434, con el enlace y la comprobación de arranque en `/api/version`.
- **Una actualización elimina el snapshot que deja un backup interrumpido** ([#565](https://github.com/MacRimi/ProxMenux/issues/565), reportado por [@kiosvantra](https://github.com/kiosvantra)). Un snapshot hecho por el usuario detiene la actualización, porque un contenedor reconstruido no puede conservarlo.
- **Un contenedor que ignora la señal de apagado se detiene a los 60 segundos**, como hace `docker stop`, durante una actualización y al recuperar una operación interrumpida.
- **Modificar y las actualizaciones aceptan toda aplicación cuya imagen declara una ruta de datos**: SearXNG, Tor, Whoogle y BIND9 la guardan en un volumen propio, Kanboard conserva sus certificados, y Chrony, Jaeger, PlantUML, UrBackup, GoToSocial, AceStream HTTP Proxy y RomM marcan las rutas que no guardan datos. Cuando una instalación aún tiene una de esas rutas dentro del contenedor, el mensaje la nombra.

## 🖥️ Monitor — actualizaciones de Proxmox y reinicios pendientes

- **La actualización de Proxmox se ejecuta como una tarea en el servidor** ([PR #551](https://github.com/MacRimi/ProxMenux/pull/551), aportado por [@Vaso73](https://github.com/Vaso73)): al cerrar el terminal o la sesión sigue en marcha, y al volver a entrar se abre la misma actualización. Una actualización terminada se abre como resultado de solo lectura.
- **Se muestra un reinicio pendiente cuando el kernel en uso es más antiguo que el instalado**, también tras actualizaciones hechas fuera del Monitor. El botón de reinicio comprueba el host, las actualizaciones activas y los bloqueos de paquetes antes de reiniciar.
- **La fila de la versión de ProxMenux** se mantiene compacta cuando la versión instalada es la última y muestra las dos cuando hay una más nueva.

## 💽 Monitor — almacenamiento

- **Los pools ZFS muestran su estructura y su estado** ([PR #561](https://github.com/MacRimi/ProxMenux/pull/561), aportado por [@DrOwl](https://github.com/DrOwl)): vdevs y sus miembros, el último scrub o resilver, errores por dispositivo, fragmentación y ratio de deduplicación, con OpenZFS 2.3 o posterior.
- **Cada disco muestra la controladora de almacenamiento a la que está conectado** ([PR #562](https://github.com/MacRimi/ProxMenux/pull/562), aportado por [@DrOwl](https://github.com/DrOwl)), en sus detalles y en la página de Hardware. Almacenamiento puede agrupar los discos físicos por controladora, una opción de Ajustes.
- **Umbrales de disco de VM en Ajustes** ([#543](https://github.com/MacRimi/ProxMenux/issues/543), sugerido por [@byte21516](https://github.com/byte21516)).
- **Todos los discos se supervisan salvo los excluidos en Ajustes**: un disco mecánico sin actividad sigue mostrando su tipo, modelo, número de serie, temperatura y datos SMART ([#542](https://github.com/MacRimi/ProxMenux/issues/542), reportado por [@ovikiss](https://github.com/ovikiss); [#553](https://github.com/MacRimi/ProxMenux/issues/553), reportado por [@peterurbanec](https://github.com/peterurbanec)). Un disco en Exclusiones de discos no recibe nada, así que puede apagarse con su propio temporizador, y un disco que ya está en reposo sigue dormido.

## 📝 Log2RAM 2.0

- **El journal y los registros de tareas de Proxmox VE y Proxmox Backup Server se quedan en disco** ([#540](https://github.com/MacRimi/ProxMenux/issues/540), reportado por [@shtefko](https://github.com/shtefko)), así que conservan su historial. Log2RAM guarda los registros que cambian constantemente, como el registro de accesos de pveproxy.
- **Una vigilancia revisa el disco en RAM cada 10 minutos**: al pasar del 85 % rota los registros, comprime los recién rotados y lo escribe todo en disco. No se vacía ningún registro.
- **Cada sincronización se fuerza a disco**, de modo que una sincronización terminada sobrevive a un corte de luz. Un Log2RAM instalado pasa a este diseño al actualizar ProxMenux, y el cambio se aplica en el siguiente arranque.

## 🔔 Notificaciones

- **Ollama (Local) admite una clave de API opcional** para servidores tras un proxy o una puerta de enlace con autenticación. La clave se guarda cifrada y se muestra enmascarada, y la prueba de conexión distingue un fallo de autenticación de un servidor al que no se llega.

## 🛠️ Correcciones

- **Los trabajos de backup del host se ejecutan según su programación**: el menú comprueba la programación al crear un trabajo, y al actualizar ProxMenux se reparan los trabajos guardados cuyo temporizador systemd no aceptaba, como `daily 02:00`.
- **Un servicio que se recarga o se reinicia cuenta como en marcha** ([#567](https://github.com/MacRimi/ProxMenux/issues/567), reportado por [@Joshua1264](https://github.com/Joshua1264)): un reinicio dispone de unos segundos para terminar, y no se saca ninguna conclusión mientras se actualizan paquetes. Un servicio que ha fallado o que nunca termina de arrancar se sigue notificando.
- **La vista de GPU Intel termina `intel_gpu_top` con cada lectura** ([#568](https://github.com/MacRimi/ProxMenux/issues/568), reportado por [@FromTheCToTheG](https://github.com/FromTheCToTheG)), lo que además hace la lectura medio segundo más rápida.
- **El uso de disco de una VM cuenta todos los sistemas de archivos del invitado** ([#559](https://github.com/MacRimi/ProxMenux/issues/559), con el arreglo propuesto por [@TheFoxCraft](https://github.com/TheFoxCraft)), también en invitados cuyo agente no indica el nombre del dispositivo, como Alpine.
- **La comprobación de LVM mantiene el filtro de Proxmox para zvols e imágenes RBD** en hosts cuyos únicos grupos de volúmenes pertenecen a sus VM ([#552](https://github.com/MacRimi/ProxMenux/issues/552), reportado por [@osipovdm-dot](https://github.com/osipovdm-dot)).
- **Un grupo de volúmenes sin volúmenes activos se considera correcto**, como un disco de otra instalación, VM o CT detenidos o un LVM compartido. Un almacenamiento que Proxmox no puede usar se sigue avisando desde la comprobación de almacenamiento.
- **El instalador de NVIDIA se detiene antes de tocar el driver si Secure Boot está activado** ([#571](https://github.com/MacRimi/ProxMenux/issues/571), reportado por [@Balethorn](https://github.com/Balethorn)), porque el kernel rechazaría el módulo sin firmar, y cualquier fallo del instalador queda en pantalla con su motivo.
- **Bitwarden reconoce el campo 2FA en el inicio de sesión del Monitor** ([#570](https://github.com/MacRimi/ProxMenux/issues/570), reportado por [@shtefko](https://github.com/shtefko)): la pista del código de backup mantiene su texto y su lugar, fuera del grupo del campo.
- **Secure Gateway se instala en hosts Proxmox sobre BTRFS** ([#564](https://github.com/MacRimi/ProxMenux/issues/564), reportado por [@78v5](https://github.com/78v5)): la plantilla de Alpine va a un almacenamiento activo que admite plantillas de contenedor.
- **Un error de E/S de disco del kernel se registra en su disco**, con su número de serie, también cuando el error nombra una partición.
- **Todas las vistas de un disco muestran el mismo tipo**: la página de almacenamiento, el detalle del disco, el informe SMART y el inventario de Audit & Report lo toman de una sola fuente. Un disco duro que smartctl no consigue leer conserva su tipo, modelo y número de serie, y un disco duro que no informa de su velocidad aparece como HDD.
- **El Monitor se instala como aplicación (PWA) desde el navegador**: sirve su propio manifiesto de aplicación web y su service worker, con los iconos de 192 y 512 px que exige Chrome.
- **Los títulos del eje Y se mantienen dentro de los gráficos de la vista general** ([PR #539](https://github.com/MacRimi/ProxMenux/pull/539), aportado por [@f3rs3n](https://github.com/f3rs3n)).
- **El catálogo de seguimiento de versiones de aplicaciones se genera desde los repositorios actuales de Helper-Scripts**.
- **La confirmación de actualización del sistema se abre con Sí seleccionado**, en el post-install y en los scripts de actualización de Proxmox VE 8 y VE 9, y la lista de paquetes se mantiene alineada.

## 🙏 Agradecimientos

- **[@jcastro](https://github.com/jcastro)** — la importación de archivos Compose con varios servicios, probada en pilas reales, dieciséis de las aplicaciones nuevas y la guía para proponer aplicaciones al catálogo OCI.
- **[@Vaso73](https://github.com/Vaso73)** — la tarea de actualización de Proxmox en el servidor y la detección de reinicios pendientes, probadas con una actualización y un reinicio reales, y la traducción al eslovaco.
- **[@DrOwl](https://github.com/DrOwl)** — el mapa de controladoras de almacenamiento y los detalles de los pools ZFS.
- **[@f3rs3n](https://github.com/f3rs3n)** — los gráficos de la vista general y la traducción al italiano.
- **Carlos Cáceres** — el informe y el ejemplo de configuración que dieron pie a la clave de API para Ollama local.
- **Todos los que han reportado un problema o sugerido una aplicación**, citados junto a cada cambio.

## 2026-10-26

### Nueva versión ProxMenux v1.2.7

![ProxMenux 1.2.7](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_127.png)

ProxMenux 1.2.7 incorpora dos herramientas nuevas. **Audit & Report** (Auditoría e informes), una página nueva en Admin de ProxMenux Monitor, documenta un nodo Proxmox, lo evalúa frente a cuarenta y tres comprobaciones e imprime el resultado como un informe que puedes entregar a otra persona, junto a un registro de todo lo que el propio ProxMenux ha cambiado en el host. **OCI manager Apps**, una entrada nueva del menú principal, instala aplicaciones directamente desde sus imágenes oficiales de contenedor como contenedores LXC nativos de Proxmox, sin ningún motor Docker: un catálogo de 514 aplicaciones, aplicaciones multicontenedor como Immich, Nextcloud y Paperless, perfiles de aceleración por hardware, actualizaciones que conservan los datos y recuperación tras una restauración o en otro host, todo ello gestionable también desde el Monitor.

A su alrededor: una **búsqueda en el menú principal** entre las opciones de ProxMenux, las aplicaciones OCI y los Helper-Scripts, **ProxMenux en Proxmox Backup Server**, los **trabajos de backup de VM y CT** gestionados desde ProxMenux, tokens de API de solo lectura que solo pueden leer, notificaciones escritas en el idioma de quien las lee, aplicaciones Docker registradas con su propia identidad, un historial de discos que sigue a cada disco por su número de serie y una larga lista de mejoras en backups, notificaciones, el Monitor, el instalador y las traducciones, en ocho idiomas.

Esta versión reúne todo lo que aportaron las betas 1.2.6.1 y 1.2.6.2. Un agradecimiento especial a [@Vaso73](https://github.com/Vaso73), [@f3rs3n](https://github.com/f3rs3n) y [@jcastro](https://github.com/jcastro). Entre los tres aportaron más de cien pull requests durante este ciclo: instalaciones reales comparadas con sus originales de Docker, ProxMenux en Proxmox Backup Server, registros privados y operaciones más rápidas en OCI manager, correcciones en el Monitor, los backups y las notificaciones, una revisión de cientos de mensajes para que cada uno diga exactamente lo que ha pasado, la documentación revisada en todos los idiomas, y el eslovaco y el italiano de todo lo nuevo. Sus pruebas y su depuración son en gran parte la razón de que esta versión esté disponible.

---

## 🔎 Audit & Report — una página nueva en Admin

La página reúne tres vistas, y todas ellas solo leen: una evaluación nunca modifica el host.

**Evaluación** analiza el nodo y enumera lo que encuentra. **Cambios** muestra lo que ProxMenux le ha hecho. **Política** es donde declaras lo que se supone que debe ser el host, que es lo que convierte una descripción en un juicio.

### La evaluación

- **Cuarenta y tres comprobaciones específicas de Proxmox** en backup, sistema, guests, seguridad, almacenamiento, red y hardware. Entre ellas: qué guests no cubre ningún trabajo de backup habilitado y qué antigüedad tienen los backups que realmente guardan los destinos; si Proxmox Backup Server verificó el backup más reciente de cada guest; cómo terminaron las ejecuciones de backup registradas; el espacio *y los inodos* de los sistemas de archivos que necesita el propio nodo; la integridad de los pools ZFS y los contadores de errores de los dispositivos; la redundancia del RAID por software y de multipath; el veredicto del propio Ceph; el quórum del clúster y los enlaces corosync que lo sostienen; la alta disponibilidad allí donde el quórum no puede responder; las particiones EFI que arrancarían el kernel; los servicios esenciales y las unidades que systemd dio por perdidas; la validez de los certificados; cómo admite SSH a root; la cadena de actualizaciones; y si funcionan los propios canales que te avisarían.
- **Cada hallazgo lleva la evidencia en la que se basa** — la salida del comando o el fragmento de configuración — junto con lo que examina la comprobación y de dónde procede la lectura. La evidencia se presenta en tablas y valores etiquetados, con nombres de campo legibles y cifras formateadas según lo que son: los bytes como tamaño, las horas como duración, un instante como fecha en tu propia configuración regional.
- **Seis resultados, cada uno con una definición que tiene que ganarse.** *Crítico* es una interrupción o una amenaza urgente para la disponibilidad, la integridad o la recuperabilidad, con evidencia. *Advertencia* es una degradación verificada, una protección esperada que no está o una política declarada que no se cumple. *Observación* es configuración, un límite o información de planificación. *Conforme* significa que el criterio se verificó y se cumple. *Sin verificar* significa que no había información suficiente para concluir. *No aplicable* significa que no había nada que evaluar.
- **Una comprobación que no se pudo evaluar dice qué no pudo leer** — el destino que rechazó la conexión, el comando que falló — junto al resultado, en lugar de en dos paneles plegados debajo de él. La falta de evidencia nunca cuenta como un resultado favorable.
- **La gravedad pertenece a la situación, no a la comprobación.** Un almacenamiento al 90 % de su capacidad y un almacenamiento inaccesible salen de la misma comprobación y ya no comparten gravedad; un hallazgo toma la gravedad más alta de los objetos sobre los que informa.
- **Los riesgos aceptados** se registran sobre un hallazgo con un motivo obligatorio y un periodo de revisión opcional. La clasificación técnica se mantiene y la decisión queda a su lado, de modo que un informe sigue mostrando que un hallazgo crítico se aceptó y quién lo aceptó. Cuando termina el periodo, el hallazgo vuelve al conjunto activo.
- **Un riesgo aceptado puede llevar una fecha de revisión sin caducidad** ([#343](https://github.com/MacRimi/ProxMenux/discussions/343), con [@Vaso73](https://github.com/Vaso73)): la decisión sigue vigente y vuelve para que se revise.
- **La evaluación describe con precisión sus propios efectos** ([PR #352](https://github.com/MacRimi/ProxMenux/pull/352), aportado por [@f3rs3n](https://github.com/f3rs3n)), y la eliminación de Lynis dice lo que ha pasado ([PR #404](https://github.com/MacRimi/ProxMenux/pull/404)).
- **Lynis se lee, no se reimplementa.** Sus advertencias conservan sus identificadores de prueba y se agrupan en una fila por cada advertencia distinta, con el número de veces que se emitió. Si Lynis está instalado pero no tiene un informe utilizable, la evaluación ofrece ejecutar uno antes de empezar, así que la decisión de invertir ese minuto es tuya.
- Los hallazgos guardan la identidad de su mensaje y sus valores en lugar de una frase ya redactada, de modo que un informe se lee en el idioma de quien lo abre.

### Cambios — lo que ProxMenux hizo en este host

La queja que más pesa contra una herramienta como esta no es que cambie cosas: es que después nadie sabe decir qué cambió. Leer el script tampoco lo resuelve — una función de cuatrocientas líneas puede alterar dos valores, y quien la lee no tiene forma de saber cuáles.

- **Tres bloques responden a las tres preguntas que de verdad se hace un administrador**: qué dejó configurado la post-instalación, qué scripts de ProxMenux escribieron en el host y qué cambió cada uno, y qué paquetes y utilidades hay ahora instalados. Cada entrada indica el script del que procede, así que un cambio se puede rastrear hasta el menú que lo hizo.
- **Solo se muestra el cambio.** `optimize_logrotate` se lee como `rotate 7` → `rotate 14`, no como cuarenta líneas de shell. Lo que se sustituyó se guarda en un almacén de contenido indexado por digest, así que sobrevive a que alguien ordene `/etc`.
- **Lo que se cambió se separa de lo que se ejecutó.** Una función que reescribe un archivo es la autora de ese cambio; una actualización lanzada desde un menú no lo es — apt decidió qué cambiaba. Ambas cosas se registran, en clases distintas, y la interfaz lo indica.
- **Cada entrada indica hasta qué punto se conoce el estado anterior**: capturado en el momento, capturado al volver a aplicarse sobre un host ya modificado, o nunca capturado porque es anterior al registro. Cada entrada declara además con qué exactitud podría deshacerse: exacta, parcial o de ninguna manera.
- **Las instalaciones registran la diferencia que produjeron**, no el nombre que se pidió: los paquetes que no estaban y ahora están, dependencias incluidas.
- **El registro muestra el host tal como está ahora**, no un log de cada vez que se ejecutó un script. Volver a ejecutar la post-instalación, pasar entre los canales estable y beta o reinstalar una utilidad actualiza la entrada existente en su sitio, con el estado de origen a un lado y el estado actual al otro.
- **Registrar nunca cuesta una operación.** Un pequeño archivo JSON escrito entero en una cola que el Monitor consolida: sin base de datos, sin Python y sin red en el lado que escribe. Si el registro no se puede escribir en absoluto, el cambio se hace igualmente.
- **La post-instalación personalizable aparece con su propia opción.** Figurine, Fastfetch y las demás opciones aplicadas desde ese menú aparecen en la sección de post-instalación con su nombre, junto a las de la post-instalación automática.
- El registro tiene su propia sección en el informe imprimible, que es donde defiende a un host.

### Política — declarar lo que se espera

- **Una evaluación puede ver lo que hace un host, no para qué sirve.** Si un guest necesita backup, si un servicio debe volver a arrancar por sí solo, si un almacenamiento es esencial: nada de eso se puede descubrir, y adivinarlo convierte configuraciones normales en alarmas. Un host sin nada declarado produce un informe completo que describe en lugar de juzgar.
- **Declarar es elegir entre lo que hay.** Los guests y los almacenamientos se listan a partir del inventario de este nodo, en lugar de escribirse por su identificador. Por guest: si se exige un backup, si se espera que arranque con el host y un objetivo de recuperación en horas cuando la carga de trabajo lo tiene. Por almacenamiento: esencial, opcional o sin especificar. Además, cada umbral con el que miden las comprobaciones, cada uno con el valor de serie como texto de ejemplo: dejar un campo vacío conserva ese valor.
- **La herencia es explícita.** *Heredar* muestra el valor predeterminado del sitio y elimina la excepción por recurso; *Sin especificar* se guarda como tal, así que no puede reactivar en silencio un requisito heredado.
- **Un guest exento sigue visible**, con la decisión que lo sacó del recuento: *excluido por política*, que es algo distinto de un riesgo aceptado. El informe indica también qué política aplicó, así que dos informes del mismo host — uno medido frente a expectativas declaradas y otro frente a ninguna — ya no se leen igual.

### Qué ha cambiado desde la última vez

- **Una evaluación tiene ahora un antes.** Cualquier ejecución puede marcarse como referencia, y cada una de las siguientes se lee frente a ella.
- **Corregido no es lo mismo que aceptado.** Un hallazgo que dejó de aparecer porque el host cambió y otro que dejó de aparecer porque alguien aceptó el riesgo salen ambos de la lista, y solo el primero es un avance. Se cuentan por separado.
- **La comparación dice hacia dónde se movió un hallazgo** ([#343](https://github.com/MacRimi/ProxMenux/discussions/343), con [@Vaso73](https://github.com/Vaso73)): peor, mejor o igual, en la vista y en el informe impreso.
- **Una comprobación que desaparece se indica como ya no evaluada**, no como resuelta: nada verificó que dejara de fallar, solo que se dejó de preguntar.

### Informes

- **Un informe responde a una pregunta**, así que el perfil selecciona tanto las comprobaciones que se ejecutan como las secciones que lleva el documento: *Auditoría completa*, *Inventario*, *Revisión de seguridad*, *Garantía de backups*, *Capacidad y desgaste* y *Diagnóstico rápido*. Cada informe específico empieza con su propia cabecera de situación. Las secciones que un perfil no pidió no aparecen, en lugar de aparecer vacías, para que una omisión nunca se lea como un resultado.
- **El documento describe el nodo antes de juzgarlo.** Primero van la identidad, el clúster, la arquitectura, los discos, la red, el almacenamiento, los guests, el passthrough y el software gestionado; después vienen los hallazgos, porque un hallazgo sobre un bridge significa poco para un lector al que no se le ha mostrado ese bridge.
- **Los diagramas recogen las relaciones, no las listas**: el procesador y la memoria en sus slots y lo que cuelga de cada controlador; el camino desde el cable hasta cada guest a través del adaptador, el bond y el bridge; dónde viven los discos de los guests y qué destino hace su backup; la pertenencia al clúster sobre los enlaces corosync que lo unen. Todos los diagramas son SVG en línea, así que se imprimen como vectores y el documento sigue siendo autónomo.
- **Diagnóstico rápido recoge solo lo que pide una decisión** — los hallazgos críticos y de advertencia con la evidencia necesaria para actuar sobre ellos, y las lecturas que no se pudieron tomar. Se siguen ejecutando todas las comprobaciones: un informe corto que se saltara comprobaciones sería rápido y poco fiable.
- **El perfil Inventario no ejecuta ninguna comprobación**, así que un nodo que nunca se ha evaluado puede generar igualmente su documento estructural: la memoria módulo a módulo con slot, tipo, velocidad y número de pieza; los discos físicos con modelo, número de serie, bus y estado SMART; los adaptadores con velocidad de enlace, driver y dirección PCI; el passthrough PCI con su grupo IOMMU; y la latencia de red por destino.
- **La sección de discos lleva el registro de observaciones**: lo que ha pasado a lo largo del tiempo, incluidos los eventos de los que un disco se recuperó, con tipo, gravedad, recuento y la primera y la última vez que se vio cada uno.
- Los informes de SMART, Lynis, latencia y auditoría comparten ahora un mismo armazón: la misma cabecera, secciones numeradas, tarjetas y avisos destacados, y una barra de acciones solo con iconos que desaparece al imprimir la página.
- **Los hallazgos de auditoría y los informes imprimibles se adaptan a pantallas estrechas** ([PR #399](https://github.com/MacRimi/ProxMenux/pull/399), aportado por [@f3rs3n](https://github.com/f3rs3n)).
- **Toda la página funciona en un móvil.** Las tablas densas se apilan en bloques en los que el encabezado acompaña al valor en lugar de desplazarse en horizontal, los controles ocupan una fila cada uno por debajo del punto de corte pequeño, y el informe se abre como una navegación real, de modo que una aplicación web instalada conserva sus propios controles para volver y cerrar.

---

## 📦 OCI manager Apps (Technology Preview) — imágenes oficiales de contenedor como LXC nativos de Proxmox

ProxMenux no construye sus propios contenedores para estas aplicaciones: lee la receta publicada de cada una y la convierte en un LXC OCI nativo de Proxmox. OCI manager Apps lleva la etiqueta Technology Preview que Proxmox VE da a los contenedores de aplicaciones creados a partir de imágenes OCI, hasta que Proxmox VE los marque como estables.

### El catálogo

- **514 aplicaciones** de LinuxServer.io, de otros repositorios públicos de imágenes y de recetas escritas para ProxMenux, con la misma disposición que los Helper-Scripts: una búsqueda, la lista completa, 29 categorías y las aplicaciones instaladas. Cada aplicación lleva su icono y las arquitecturas que admite su imagen.
- **Una ✓ marca lo que se ha probado de verdad.** 43 aplicaciones muestran *Verificado*: 41 probadas en el laboratorio de ProxMenux, y PocketBase y Glances probadas por la comunidad, por [@Vaso73](https://github.com/Vaso73). Un formulario de issue registra una prueba nueva, y quien la hace aparece en los créditos de `oci/VALIDATION.md`.
- **Files & Sharing es una categoría propia**, con las dieciséis aplicaciones que sirven o sincronizan archivos. Entre ellas está **ShareCoveX**, un servidor de archivos con panel web que publica directorios por SMB, NFS o ambos, con usuarios de Samba y destinos de Time Machine.
- **También se puede instalar una imagen que no está en el catálogo**, a partir de su archivo Compose, un comando `docker run` o su referencia, con el resultado a la vista para revisarlo antes de crear ningún LXC.
- **Se puede instalar un oci-compose escrito a mano.** *Instalar una imagen que no está en el catálogo* acepta el archivo JSON desde el que se instala una aplicación: pegado en la terminal, leído desde el host o descargado desde una dirección. El archivo indica la imagen, sus puertos, variables y volúmenes, y lo que pregunta la instalación; ProxMenux completa el resto, lo comprueba y señala cada error por su campo. `oci/README.md` describe el formato bloque a bloque, con dos ejemplos en `oci/examples/`.

### Instalar una aplicación

- **Los menús de OCI manager Apps numeran sus opciones**, como hace el resto de ProxMenux, así que cada descripción dispone de todo el ancho; un almacenamiento, un bridge o un dispositivo conserva su nombre.
- **OCI manager Apps se abre en Proxmox VE 9.1 o posterior**, la primera versión que ejecuta imágenes OCI como contenedores LXC. En un host más antiguo lo indica, con la versión instalada, antes de instalar nada.
- **La página de una aplicación muestra lo que va a crear antes de instalar nada**: su imagen, la dirección en la que responderá, dónde van sus datos persistentes, los perfiles de aceleración que ofrece y, en una aplicación multicontenedor, cada contenedor del conjunto.
- **Dos formas de instalar.** La predeterminada pregunta lo que decide cualquier instalación (almacenamiento, dónde van sus datos, DHCP o dirección estática, cómo arranca) y toma el resto de la receta. La avanzada abre todas las decisiones en orden: VMID y recursos, cada ruta de datos con su ubicación, almacenamiento y tamaño, rutas y dispositivos adicionales, la red, los ajustes de la aplicación, la GPU y cómo arranca.
- **Cada pregunta dice lo que pide**, con un ejemplo o un valor propuesto. Una aplicación que necesita una base de datos o un servidor Redis ya en marcha, como BookStack, NetBox o Manyfold, lo indica primero, con la dirección de la documentación de su imagen.
- **A una aplicación no se le pregunta su propia dirección.** BookStack, Healthchecks, Speedtest Tracker y NetBox reciben la dirección del contenedor: la fija o la que asigna DHCP, obtenida antes de que la aplicación arranque por primera vez.
- **Las carpetas de datos pertenecen a la aplicación.** Descargas, series, música, libros y backups se crean para el usuario con el que se ejecuta la aplicación, como volumen del contenedor o como directorio del host, y un volumen nuevo empieza con lo que la imagen contiene en esa ruta.
- **FileBrowser Quantum abre la carpeta que se le indica.** Arranca con la configuración de su receta, escrita para la versión 2 de la aplicación, que sirve la carpeta elegida en la instalación. El archivo inicial que escribe una receta sustituye a la copia que trae la imagen en un volumen nuevo, y nunca a un archivo que ya estuviera allí.
- **Las imágenes de registros privados se instalan y se actualizan** ([PR #460](https://github.com/MacRimi/ProxMenux/pull/460), aportado por [@jcastro](https://github.com/jcastro), y solicitado por varios usuarios). *Cuentas de registro* guarda una cuenta en cuanto el registro la acepta, y un registro que rechaza una imagen ofrece iniciar sesión en ese mismo momento. Las cuentas se guardan en `/etc/pve/priv` para todos los nodos del clúster, y las usan las actualizaciones, la vigilancia y el Monitor.
- **Los dispositivos USB y serie se eligen de una lista**, por nombre y tipo, y todas las aplicaciones aceptan rutas y dispositivos adicionales en la instalación avanzada.
- **Las aplicaciones arrancan con la memoria que necesitan**: 1024 MB, salvo que la receta pida más o fije un límite.
- **El resumen termina con lo necesario para usar la aplicación**: su dirección, y el usuario y la contraseña con los que iniciar sesión. Un servicio sin interfaz web, como MariaDB, PostgreSQL o un servidor SSH, se indica por su dirección y su puerto.
- **Un valor mal escrito vuelve a hacer la misma pregunta**, no se acepta una dirección estática que ya esté en uso en la red, y la creación del contenedor muestra su progreso mientras se desempaqueta una imagen grande.
- **Se instalan las imágenes construidas desde cero con un usuario numérico**, como ddns-updater: el contenedor se crea a partir de una copia de la imagen que añade los `/etc/passwd` y `/etc/group` que necesita Proxmox VE, y la aplicación se ejecuta con el usuario y el grupo que declara la imagen. La imagen descargada se conserva tal como estaba.
- **La imagen descargada se puede eliminar al terminar la instalación**, y las imágenes que no usa ninguna instalación se eliminan solas.

### Aplicaciones formadas por varios contenedores

- **Un LXC por servicio**, conectados a través de un bridge privado propio y arrancados en orden. Immich, Nextcloud, Paperless y Tandoor tienen sus propias recetas, otras diez proceden de su archivo Compose publicado, y la suite Arr instala cada aplicación como un LXC independiente conectado con los demás.
- **Immich pregunta qué ejecuta su vídeo y su reconocimiento**: la CPU o cada GPU del host, juntas o repartidas entre dos GPU, con VA-API o NVENC para el vídeo y OpenVINO, ROCm o CUDA para el reconocimiento.
- **La dirección que se ofrece es la que puede alcanzar un navegador**: la dirección de LAN del contenedor, en el resumen y en sus notas de Proxmox.

### Aceleración por hardware

- **El menú de aceleración ofrece solo lo que el host puede ejecutar**: NVIDIA con el driver y el Container Toolkit, Intel o AMD donde esa GPU está presente. El render node propuesto es el de esa GPU.
- **Las aplicaciones de IA usan la imagen construida para la GPU elegida.** Ollama incorpora un perfil AMD (ROCm), llama.cpp ofrece CPU, CUDA, ROCm y SYCL, y Faster Whisper y Piper ofrecen NVIDIA.
- **Frigate detecta objetos con una GPU AMD, una NPU Intel o un Coral** (NPU y Coral sugeridos por [@jcastro](https://github.com/jcastro)), y su detector de CPU funciona en procesadores AMD.
- **ROCm se ofrece según la generación de la GPU AMD**, como opción experimental en aquellas para las que la imagen no trae kernels, e Immich comprueba la GPU con una inferencia real antes de aceptarla.

### Almacenamiento y directorios compartidos

- **Un directorio del host que ya existe se puede abrir a la aplicación que lo comparte**, con reglas de acceso (ACL) que dejan intacto el propietario de los archivos.
- **Un directorio compartido del host muestra lo que el host tiene montado dentro de él**: recursos compartidos de red, discos y datasets ZFS, también los que se montan mientras el contenedor está en marcha.
- **Un directorio compartido del host se reconoce por su sistema de archivos**, así que una aplicación se sigue actualizando después de que el host se reinicie o de que un disco vuelva con otro nombre de dispositivo (reportado por Charly Silva).
- **El instalador propone el sitio que cada aplicación espera para una ruta**: una biblioteca, una carpeta de grabaciones o los archivos de los que Duplicati hace backup se proponen en un directorio del host, y se puede elegir igualmente un disco del contenedor.

### Actualizar, modificar y recrear

- **Una actualización sustituye la imagen y conserva los datos.** Se hace un backup del contenedor, se reconstruye a partir de la imagen nueva y se le pide que responda antes de dar la operación por buena; si no responde, todo vuelve a como estaba. Los cambios de recursos hechos desde Proxmox se mantienen.
- **Todas las aplicaciones instaladas se pueden actualizar y modificar**, incluidos los contenedores privilegiados, los monitores del host y las aplicaciones de la suite Arr.
- **Modificar** cambia los ajustes de una aplicación instalada; en una multicontenedor añade o elimina rutas y dispositivos adicionales sin reconstruir nada, y cambia lo que ejecuta el reconocimiento en Immich.
- **Una aplicación multicontenedor se puede reconstruir tal como está** ([PR #423](https://github.com/MacRimi/ProxMenux/pull/423), aportado por [@Vaso73](https://github.com/Vaso73)). *Recrear todos los contenedores con su configuración guardada* reconstruye cada contenedor a partir de la imagen con la que se instaló.
- **Las etiquetas de Proxmox se pueden cambiar libremente** ([PR #473](https://github.com/MacRimi/ProxMenux/pull/473), aportado por [@jcastro](https://github.com/jcastro)): Actualizar, Modificar y Recrear conservan las etiquetas que tiene un contenedor, o ninguna si se eliminaron, también en los contenedores de una aplicación multicontenedor.
- **Un volumen montado en solo lectura se deja tal como está** al reconstruir un contenedor ([PR #494](https://github.com/MacRimi/ProxMenux/pull/494), aportado por [@jcastro](https://github.com/jcastro)), como `/run/secrets`; no se tocan sus archivos, su propietario ni sus permisos.
- **Una aplicación que se ejecuta con un usuario que su imagen no incluye recibe `/` como directorio personal** ([PR #496](https://github.com/MacRimi/ProxMenux/pull/496), aportado por [@Vaso73](https://github.com/Vaso73)), como hace Docker, y el archivo de usuarios de la imagen se lee sin seguir enlaces.
- **Los servicios que no son páginas web se actualizan y se recuperan como los demás**: MariaDB, SSH o un servidor de voz responden por su propio protocolo, y Actualizar, Modificar y Recuperar toman esa respuesta como señal de que el servicio está en marcha.
- **El backup de una operación se puede hacer en otro almacenamiento** cuando no cabe en el disco del sistema, y una operación que no tiene espacio lo indica antes de detener nada.
- **Una descarga de imagen o un backup de trabajo dañados se escriben una segunda vez** antes de que nada falle, y una actualización fallida no deja ningún contenedor temporal.
- **Si un registro falla un momento, se le vuelve a preguntar** hasta tres veces antes de que una actualización se rinda, y un fallo dice por qué: el registro ha limitado las consultas, ha denegado el acceso, no tiene la imagen o no se ha podido conectar con él.
- **Modificar es un menú de ajustes** ([PR #495](https://github.com/MacRimi/ProxMenux/pull/495), aportado por [@jcastro](https://github.com/jcastro)): cada fila muestra el valor actual, solo se edita el ajuste elegido, y los cambios se guardan hasta que se revisan y se aplican juntos, o se descartan. Actualizar las opciones del catálogo es una entrada más del menú.
- **Gestionar se abre al instante** ([PR #493](https://github.com/MacRimi/ProxMenux/pull/493), aportado por [@jcastro](https://github.com/jcastro)): la configuración de cada aplicación solo se vuelve a leer cuando ha cambiado, así que un host con 26 aplicaciones pasa de 15 segundos a una fracción de segundo.
- **Modificar y Actualizar se abren sin esperas** ([PR #498](https://github.com/MacRimi/ProxMenux/pull/498), aportado por [@jcastro](https://github.com/jcastro)): el espacio para el backup se comprueba una vez aceptada la operación, y la tecla Esc vuelve atrás al instante.
- **Modificar cambia el contenedor en marcha cuando puede** ([PR #497](https://github.com/MacRimi/ProxMenux/pull/497), aportado por [@jcastro](https://github.com/jcastro)): la CPU y la memoria se aplican en caliente, y la red, las variables, las rutas del host y los dispositivos se cambian en su sitio, con marcha atrás si falla un paso. Solo lo que no se puede cambiar en su sitio reconstruye el contenedor.
- **Las variables cambiadas en Proxmox se conservan.** Una contraseña cambiada tras el primer inicio de sesión, o una variable añadida desde Proxmox, se muestra por su nombre, sin su valor, y se guarda en el oci-compose antes de que Actualizar o Modificar continúen.
- **La imagen descargada solo se ofrece para eliminarla después de reconstruir un contenedor a partir de ella**, no después de un cambio aplicado al contenedor en marcha.
- **La lista de aplicaciones instaladas vuelve después de cada operación**, ya sea una actualización, un cambio o una eliminación, sin volver a leer todas las aplicaciones.
- **Una aplicación que monta una ruta de sistema del host, como `/run/dbus` en Home Assistant o `/run/udev` en Roon Server, se actualiza y se modifica como cualquier otra** ([#531](https://github.com/MacRimi/ProxMenux/issues/531), reportado por [@nortuzar](https://github.com/nortuzar)).

### Vigilancia, backups y clústeres

- **Una aplicación se puede poner bajo vigilancia.** Proxmox no tiene política de reinicio; con la vigilancia activada, una aplicación que se detiene por sí sola se vuelve a arrancar, con una notificación. Nunca se deshace una parada pedida por el usuario, un backup, una migración o una operación de ProxMenux.
- **Una aplicación multicontenedor arranca mientras se hace el backup de uno de sus contenedores.** Su arranque espera a que vzdump libere ese contenedor y después continúa, y la vigilancia también espera. Al actualizar ProxMenux, las aplicaciones ya instaladas reciben el nuevo hook de arranque.
- **La vigilancia solo rearranca la aplicación que vigila** ([PR #529](https://github.com/MacRimi/ProxMenux/pull/529), aportado por [@jcastro](https://github.com/jcastro)): antes de arrancar un contenedor comprueba que sigue siendo la instalación que registró, así que un VMID reutilizado por otro contenedor, como el que guarda los discos durante una actualización, nunca se arranca por error.
- **El registro de una aplicación viaja con su contenedor.** Una copia vive dentro de él y otra en `/etc/pve`, así que un backup de vzdump o de PBS siempre lo lleva.
- **Se ofrece recuperar una aplicación restaurada**, en una instalación nueva de Proxmox, en otro host o con otro ID. La recuperación repone lo que el host guardaba para ella, como la red privada de una aplicación multicontenedor, y lo comprueba todo antes de modificar el host.
- **En un clúster, el registro sigue al contenedor.** Una aplicación de un solo contenedor migrada o movida por HA arranca y se registra en el nodo al que llega.
- **Un contenedor que se reinicia a sí mismo conserva su dirección DHCP**, como hace Home Assistant OS desde sus ajustes.

### Eliminar una aplicación

- **Todo lo que la instalación guardó en el host se elimina con ella** y el resultado indica si algo quedó sin hacer ([PR #402](https://github.com/MacRimi/ProxMenux/pull/402), aportado por [@f3rs3n](https://github.com/f3rs3n)). Los directorios del host se conservan, y una aplicación de la suite Arr se elimina por separado.

### Probadas frente a sus originales de Docker (aportado por [@Vaso73](https://github.com/Vaso73))

Instalaciones reales comparadas una junto a otra con las mismas imágenes en Docker, y lo que aportaron:

- **Los datos iniciales de una imagen llegan a su volumen nuevo** ([PR #394](https://github.com/MacRimi/ProxMenux/pull/394)), como necesita PocketBase.
- **Un monitor del host es accesible a través del firewall, si se pide** ([PR #393](https://github.com/MacRimi/ProxMenux/pull/393), [PR #395](https://github.com/MacRimi/ProxMenux/pull/395)): Glances recibe una regla acotada, que se confirma por separado y se elimina con la aplicación.
- **Los miembros de una pila guardan sus datos en un volumen preparado** ([PR #410](https://github.com/MacRimi/ProxMenux/pull/410)), incluida la ruta de datos de las imágenes actuales de PostgreSQL.
- **Stremio, Uptime Kuma y las imágenes que necesitan un directorio personal arrancan como en Docker** ([PR #411](https://github.com/MacRimi/ProxMenux/pull/411), [PR #412](https://github.com/MacRimi/ProxMenux/pull/412), [PR #413](https://github.com/MacRimi/ProxMenux/pull/413)).

---

## 📱 Aplicaciones OCI en ProxMenux Monitor

- **La pestaña App registra lo que instaló ProxMenux.** La aplicación de un contenedor OCI se registra sola con su nombre, logotipo, dirección y seguimiento de versiones, leídos del registro de la instalación, también mientras el contenedor está detenido. Cada servicio que sirve una aplicación tiene su propio enlace, y un servicio sin interfaz web muestra su dirección y su puerto como texto.
- **Una aplicación instalada desde el menú aparece sola en el Monitor.** La página Apps y la lista de contenedores la registran a los pocos segundos de terminar su instalación, sin abrir su contenedor.
- **Las actualizaciones se siguen por la imagen.** La tarjeta muestra la versión de la aplicación y la imagen que ejecuta, con su fecha de compilación y su digest; una imagen nueva con la misma etiqueta es una actualización.
- **La pestaña Actualizaciones actualiza y modifica el contenedor.** **Actualizar** y **Modificar** abren la terminal del Monitor con el mismo flujo que el menú OCI. El backup hecho antes de actualizar se puede conservar, las actualizaciones de imagen se pueden programar, una aplicación multicontenedor se actualiza desde su contenedor principal y una aplicación restaurada muestra un botón **Recuperar**.
- **Una pestaña Registros nueva muestra lo que la aplicación escribe en su consola**, guardado en el host desde el primer arranque: las últimas líneas desde el último arranque, seguidas en directo, con un filtro y una descarga.
- **La consola de Proxmox de un contenedor OCI abre una shell**, el equivalente a `docker exec`, siempre que la imagen incluya una.
- **El interruptor Vigilancia** está en el modal del contenedor, debajo de Iniciar al arrancar.
- **Una operación OCI envía una sola notificación con su resultado**, en lugar de una por paso. Modificar y la reconstrucción de una aplicación multicontenedor tienen notificaciones propias.
- **El icono de actualización de la página Apps abre la pestaña Actualizaciones** de ese contenedor.

---

## 🔎 Búsqueda en el menú principal

- **El menú principal se abre con Buscar opciones y aplicaciones.** Un nombre o una parte de él encuentra una opción de ProxMenux, una aplicación del catálogo OCI o un Helper-Script, en ese orden, primero por nombre y después por categoría.
- **Cada resultado abre lo que dice su nombre**: un script en su primera pantalla, una aplicación en su página, una opción de la post-instalación o una utilidad del sistema en su lista, ya marcada. La búsqueda en sí no ejecuta nada.
- **El catálogo de Helper-Scripts se guarda en el host** y se actualiza una vez al día, así que la búsqueda responde también sin conexión.

---

## 🧩 Los addons de Helper-Scripts se ejecutan donde corresponde

- **Un addon se ejecuta donde indica su catálogo**: en el host Proxmox, dentro de un LXC elegido de una lista, o donde se elija cuando puede ser en ambos. Un LXC detenido se arranca tras confirmarlo, y los contenedores OCI quedan fuera.
- **Las descripciones y las notas se muestran como texto plano**, y un script se descarga completo antes de ejecutar nada.

---

## 🗄 ProxMenux en Proxmox Backup Server ([PR #467](https://github.com/MacRimi/ProxMenux/pull/467), aportado por [@jcastro](https://github.com/jcastro))

- **ProxMenux se instala en un Proxmox Backup Server** con el mismo comando que en PVE, y abre un menú propio: versión y paquetes, datastores, tareas recientes, utilidades del sistema y una actualización de paquetes que muestra su plan antes de aplicarlo.
- **El menú de post-instalación funciona en PBS**: Automático, Personalizable, actualizaciones y desinstalación, con las opciones que tienen sentido en un servidor de backups. Sin suscripción, ofrece el repositorio no-subscription antes de actualizar, y Community Scripts muestra la post-instalación de PBS y el microcódigo de los Helper-Scripts.
- **El Monitor de un PBS tiene el diseño del de PVE**: la misma cabecera, salud y administración, gráficas de CPU, memoria y red a partir del histórico que guarda PBS, una pestaña Datastores con el uso de cada datastore y los discos y pools del servidor, y una pestaña Tareas con las tareas recientes y las programaciones de mantenimiento. Lo que solo aplica a PVE queda fuera, ajustes incluidos.
- **Los trabajos de mantenimiento de un PBS muestran el estado de su última ejecución** también en su propio Monitor, leído de la API de PBS como en un PBS remoto.
- **Log2RAM comprime al momento los logs rotados**: el log rotado más reciente ya no se queda sin comprimir en `/var/log`, algo que en un PBS con mucha actividad llenaba un Log2RAM de 128M e impedía registrar sus tareas. A los hosts que ya tienen Log2RAM o la optimización de logrotate se les ofrece la actualización en *Ajustes → ProxMenux Optimizations*.
- **Un PBS remoto se puede vigilar desde PVE** en *Backup → Proxmox Backup Server*. Al iniciar sesión con un usuario y una contraseña de PBS se crea un token de API de solo lectura para el Monitor y solo se guarda ese token, o se puede introducir un token existente. La huella del certificado se comprueba antes de enviar ninguna credencial. Los servidores PBS configurados como almacenamiento se ofrecen con su dirección y su huella ya rellenadas, y un PBS instalado en el mismo host se lee directamente, sin token.

---

## 💾 Trabajos de backup de VM y CT gestionados desde ProxMenux ([PR #421](https://github.com/MacRimi/ProxMenux/pull/421), aportado por [@MattiaC46](https://github.com/MattiaC46))

- **La pestaña Backup del Monitor tiene dos vistas, «Host» y «VM y LXC».** La segunda, y el menú Backup y restauración del host, listan los trabajos programados de Proxmox, los mismos que Datacenter → Backup, y los crean, editan, habilitan, deshabilitan, eliminan y ejecutan a través de la API de Proxmox.
- **Ejecutar ahora inicia una tarea de Proxmox en cada nodo que tiene un guest del trabajo.** Cambiar un trabajo requiere una sesión de administrador; un token de API de solo lectura solo puede listarlos.

---

## 💾 Backups y restauración

- **Los backups de VM y CT se pueden seleccionar y eliminar desde el Monitor** ([PR #461](https://github.com/MacRimi/ProxMenux/pull/461), aportado por [@jcastro](https://github.com/jcastro)): hasta 20 a la vez, tras una confirmación, a través del propio Proxmox. Un backup protegido no se puede seleccionar, y un lote que incluya uno se rechaza entero.
- **La retención de cada almacenamiento de backups se edita desde el Monitor** ([PR #462](https://github.com/MacRimi/ProxMenux/pull/462), aportado por [@jcastro](https://github.com/jcastro)): conservar todos, un número de backups por periodo o el valor predeterminado de Proxmox. Al guardar se cambia la política en Proxmox y no se elimina ningún backup.
- **Las notificaciones de backup dicen cómo terminó el trabajo** ([PR #406](https://github.com/MacRimi/ProxMenux/pull/406), aportado por [@f3rs3n](https://github.com/f3rs3n)): limpio, con advertencias, fallido o sin confirmar, indicando el guest que falló y manteniendo legibles los diagnósticos largos. El resumen de recuperación cuenta cada guest una sola vez ([PR #356](https://github.com/MacRimi/ProxMenux/pull/356)).
- **Un backup iniciado desde el Monitor se ejecuta en su propia unidad de systemd** y continúa pase lo que pase con el Monitor.
- **El backup del host funciona en un host con SELinux** ([#398](https://github.com/MacRimi/ProxMenux/issues/398), reportado por [@sbaghdadi](https://github.com/sbaghdadi)) y guarda todo el estado de ProxMenux en el host bajo `/var/lib/proxmenux`.
- **Se notifica cada ejecución del backup del host** ([#425](https://github.com/MacRimi/ProxMenux/discussions/425), reportado por @sahartford): cada ejecución se envía al terminar, como un backup de VM o CT, también en un canal con el resumen diario activado y con HTTPS activado en el Monitor.
- **Un repositorio Borg remoto se autentica con la clave guardada en su destino** ([#357](https://github.com/MacRimi/ProxMenux/issues/357), reportado por [@bartclone](https://github.com/bartclone)), ofreciendo solo esa clave, y conserva su ruta remota tal como se escribió.
- **La lista de backups del host muestra los backups de este nodo en un clúster** ([#445](https://github.com/MacRimi/ProxMenux/issues/445), solicitado por [@Joshua1264](https://github.com/Joshua1264)): una opción Este nodo / Todos los nodos, con un recuento que la acompaña, separa los backups de otros nodos guardados en un PBS o un repositorio Borg compartidos.
- **Un backup local del host hecho por un trabajo que ya no existe se marca como Trabajo anterior** ([#446](https://github.com/MacRimi/ProxMenux/issues/446), solicitado por [@Joshua1264](https://github.com/Joshua1264)), a partir del trabajo y el nodo registrados con el backup. Se conserva hasta que se elimina, y al eliminarlo se eliminan también su archivo de metadatos y su log.
- **Una restauración del host solo se programa cuando está completa** ([PR #341](https://github.com/MacRimi/ProxMenux/pull/341), aportado por [@f3rs3n](https://github.com/f3rs3n)): cada restauración se prepara en su propio directorio y pasa a ser la pendiente solo cuando todos los pasos han tenido éxito.

### 🔐 Restauración del certificado web del nodo ([#333](https://github.com/MacRimi/ProxMenux/issues/333), reportado por [@tropicaljoe](https://github.com/tropicaljoe))

- Los backups del host ya conservaban el par de certificados local del nodo; la restauración posterior al arranque lo asigna ahora del nodo de origen al actual, en lugar de dejar Proxmox con su certificado generado.
- Antes de instalarlo, ProxMenux valida el certificado, rechaza las claves privadas cifradas o no válidas y confirma que ambas claves públicas coinciden; un par incompleto deja intacto el certificado actual y añade una advertencia al resultado de la restauración. La instalación se hace mediante `pvenode cert set`, seguida de la verificación de la huella y del servicio, con vuelta al certificado anterior si esa verificación falla.

---

## 🟢 Instalador de NVIDIA y passthrough de GPU

- **El NVIDIA Container Toolkit se instala con el driver.** Es lo que permite que un contenedor vea la GPU del host. También se puede reinstalar por separado, y queda registrado en la vista Cambios de Audit & Report.
- **El selector de versiones ofrece los drivers que admiten la GPU y pueden compilarse para el kernel en uso**, y se abre en unos cinco segundos.
- **Se comprueba que una versión compila antes de eliminar el driver que funciona.** Una que no compila vuelve a la lista con el driver actual intacto, y la respuesta se recuerda para ese kernel.
- **El resultado indica lo que hace el driver**: un driver que se instala pero no controla la GPU se registra como fallido, con el motivo que da el propio kernel.
- **Añadir una GPU NVIDIA a una VM vuelve a escribir su regla VFIO cuando falta** (reportado por kn): un host al que se le eliminó la regla a mano la recupera, y se le pide reiniciar, en lugar de darlo por ya configurado.
- **Cambiar el modo de una GPU no afecta a sus vecinos** ([#435](https://github.com/MacRimi/ProxMenux/issues/435), reportado por [@LucasR3C3](https://github.com/LucasR3C3)). Una GPU es su propia función, el audio de su slot y los dispositivos de su grupo IOMMU. En una APU AMD, un controlador USB que comparte el slot de los gráficos integrados se queda en la VM a la que se pasó cuando la GPU vuelve al modo LXC o pasa a otra VM.
- **Los contenedores creados a partir de una imagen OCI quedan fuera de los menús LXC que instalan dentro de un contenedor**: propagación del driver, Añadir GPU a un LXC, Coral, discos y recursos compartidos. Sus dispositivos y rutas se cambian desde OCI manager Apps.

---

## 💽 Discos

- **Las observaciones de un disco pertenecen a su número de serie.** Un disco sustituido empieza con un historial limpio, el historial sigue a un disco a otro nombre de dispositivo y es permanente: la misma observación vista de nuevo suma a su recuento.
- **Los discos mecánicos pueden entrar en reposo** ([#347](https://github.com/MacRimi/ProxMenux/issues/347), reportado por [@spectante](https://github.com/spectante)). Un disco rotacional que no se está usando no se lee en absoluto, la vista de almacenamiento muestra *Inactivo* o *Excluido* junto a *En reposo*, y *Ajustes → Exclusiones de discos* deja un disco fuera de todas las lecturas programadas.
- **Las comprobaciones de LVM no tocan los discos excluidos ni los inactivos** ([PR #464](https://github.com/MacRimi/ProxMenux/pull/464), aportado por [@jcastro](https://github.com/jcastro)): mientras un disco está excluido, inactivo o dormido, el análisis lee solo los volúmenes físicos LVM de los demás discos, y sus propias lecturas no hacen que un disco se siga contando como ocupado.
- **El formateo de discos conserva lo que promete conservar** ([PR #339](https://github.com/MacRimi/ProxMenux/pull/339), [PR #340](https://github.com/MacRimi/ProxMenux/pull/340), aportado por [@f3rs3n](https://github.com/f3rs3n)): eliminar firmas deja intacta la tabla de particiones, y el disco del sistema se reconoce a través de LVM, RAID o ZFS apilados.
- **El resumen de almacenamiento distingue las temperaturas de disco no disponibles y matiza el estado SMART** ([PR #365](https://github.com/MacRimi/ProxMenux/pull/365), [PR #372](https://github.com/MacRimi/ProxMenux/pull/372), aportado por [@f3rs3n](https://github.com/f3rs3n)).
- **Un aviso de smartd sobre su propia configuración, o de fstrim en un disco que no admite discard, no se notifica como un fallo.**
- **Los puntos de montaje de volúmenes en almacenamiento de bloques muestran su uso** en la pestaña Puntos de montaje.

---

## 🔔 Notificaciones

- **Notificaciones en el idioma de quien las lee** ([PR #348](https://github.com/MacRimi/ProxMenux/pull/348), aportado por [@Vaso73](https://github.com/Vaso73)): los títulos, los cuerpos, las etiquetas de canal y los resúmenes diarios siguen el idioma elegido para las notificaciones, los mensajes largos de Telegram se dividen sin romper su formato y la redacción se revisó a mano.
- **Las alertas de temperatura y de salud incluyen sus valores** ([PR #408](https://github.com/MacRimi/ProxMenux/pull/408), aportado por [@f3rs3n](https://github.com/f3rs3n)): la lectura, el umbral y la categoría en el idioma de quien las lee.
- **Una notificación de evento del clúster dice lo que ha pasado** ([PR #403](https://github.com/MacRimi/ProxMenux/pull/403), aportado por [@f3rs3n](https://github.com/f3rs3n)), con el mensaje original de Proxmox.
- **Un nodo del clúster que cae o vuelve se notifica por su nombre** ([PR #444](https://github.com/MacRimi/ProxMenux/pull/444), aportado por [@fklnc94](https://github.com/fklnc94)), a partir de los cambios de pertenencia que corosync informa en los demás nodos.
- **Un problema de salud que vuelve se notifica de nuevo** ([PR #443](https://github.com/MacRimi/ProxMenux/pull/443), aportado por [@f3rs3n](https://github.com/f3rs3n)): una condición que se resolvió y reaparece es un episodio nuevo, que aparece como activo y se notifica una vez. Los descartes, también los permanentes, se mantienen tal como se establecieron.
- **Apprise explica cómo configurar Slack y Matrix** ([PR #463](https://github.com/MacRimi/ProxMenux/pull/463), aportado por [@jcastro](https://github.com/jcastro)), con direcciones de ejemplo y su documentación, y una recuperación se envía como éxito, en verde, como en los demás canales.
- **Los ajustes de notificaciones muestran el historial de entregas** ([#425](https://github.com/MacRimi/ProxMenux/discussions/425), reportado por @sahartford): las últimas 20 notificaciones con el resultado de cada envío, el error cuando alguno falló y cada ejecución del resumen diario, también los días sin nada que enviar.
- **Las notificaciones de Proxmox llegan con HTTPS activado en el Monitor**, a través de un listener local que solo responde al webhook de notificaciones.
- **El Monitor no toca `/etc/pve` mientras Proxmox reinicia su servicio de clúster** ([#427](https://github.com/MacRimi/ProxMenux/issues/427), reportado por [@shtefko](https://github.com/shtefko)). Los ajustes de notificaciones solo se escriben mientras `/etc/pve` está montado y solo cuando cambian, sus copias se guardan con ProxMenux, y al desinstalar el Monitor se elimina su destino de Proxmox.
- **Un patrón de log solo se notifica como persistente mientras sigue repitiéndose** ([#386](https://github.com/MacRimi/ProxMenux/issues/386), reportado por [@Joshua1264](https://github.com/Joshua1264)).
- **Una alerta descartada de forma permanente sigue descartada** (reportado por Maragath): mientras dure la condición, cuando se recupera y vuelve, y al guardar los ajustes de supresión, hasta que se vuelve a activar desde Supresiones activas.
- **Los almacenamientos excluidos quedan fuera de la alerta de capacidad** (reportado por @christiannieveslauz), y un almacenamiento que se está llenando indica cuánto está ocupado.
- **Un bridge privado sin nada conectado no se notifica como caído.**
- **Los iconos de los campos de una notificación también se muestran en francés** ([PR #523](https://github.com/MacRimi/ProxMenux/pull/523), aportado por [@f3rs3n](https://github.com/f3rs3n)), donde un espacio de no separación precede a los dos puntos de cada etiqueta.
- **Un problema de salud de una VM o un CT nombra a la máquina**, como un comando QMP que no respondió durante un backup, en su notificación y en el resumen de las horas de silencio, y una recuperación muestra su categoría por su nombre, como *Máquinas virtuales y contenedores*, en el idioma del lector.
- **La reescritura con IA funciona con los modelos actuales de Claude** ([PR #530](https://github.com/MacRimi/ProxMenux/pull/530), aportado por [@MaEscalanteHe](https://github.com/MaEscalanteHe)): la lista de Anthropic pasa a la familia 5.x, con Claude Haiku 5.5 como recomendado, y si un modelo rechaza la petición o responde sin texto se envía la notificación original.
- **La reescritura con IA funciona con los modelos actuales de OpenAI** ([PR #532](https://github.com/MacRimi/ProxMenux/pull/532), aportado por [@MaEscalanteHe](https://github.com/MaEscalanteHe)): la lista pasa a GPT-5.x y GPT-6 con GPT-6 Luna recomendado, y cada modelo recibe los parámetros que acepta. Un modelo guardado que sale de la lista se sustituye por el recomendado, con un aviso.
- **Las listas de modelos de IA se han revisado con cada proveedor**: Gemini añade 3.6, 3.7 y 3.8 Flash, Groq añade GPT-OSS 120B y se han eliminado los modelos de Groq y OpenRouter que ya no se sirven.

### 📦 Notificaciones agrupadas de actualizaciones de aplicaciones

- **Una comprobación automática produce ahora una notificación completa en lugar de un mensaje por aplicación.** Las actualizaciones pendientes se agrupan por LXC y conservan el nombre de la aplicación y las versiones instalada y disponible, así que una bandeja de entrada más tranquila no te cuesta el detalle.
- Un análisis con una sola aplicación pendiente mantiene la notificación individual, y las comprobaciones explícitas que haces tú siguen siendo individuales. El ajuste existente **Actualización de aplicación disponible** controla ambas formas, y se siguen respetando las exclusiones por aplicación.

### 🧭 Notificaciones de salud de guests según el nodo propietario en el clúster

- **La capacidad del rootfs de los LXC y de los sistemas de archivos de las VM la evalúa solo el nodo que es propietario del guest en ese momento**, así que varias instancias del Monitor en un clúster ya no registran ni notifican la misma condición por separado. Las actualizaciones de disco del Guest Agent siguen el mismo límite.
- Un guest que se mueve entre nodos se retira en silencio en el anterior. Una migración no se notifica como una recuperación; el nuevo propietario es responsable de la condición actual.

### ⚙️ Diagnósticos del kernel atribuibles

- **Un diagnóstico del kernel se notifica por la línea que lo explica.** Las advertencias del kernel, las tareas bloqueadas, los lockups, los fallos de protección, los oops y los diagnósticos de seguridad de memoria indican ahora el tipo de diagnóstico, el proceso y el componente cuando están presentes, e incluyen el fragmento del journal que los rodea — en lugar de un simple marcador `Call Trace:` que no identifica nada y podía contar un incidente dos veces.
- **Las advertencias del kernel y las trazas de diagnóstico tienen su propio interruptor por canal**, y los resúmenes ocultos de ráfagas heredan la categoría del evento que resumen, así que silenciar un evento silencia también su `+N more`.

### 📮 Entrega de notificaciones

- **Los eventos retenidos durante las Horas tranquilas se liberan cuando se cierra la franja**, y la liberación se registra como cualquier otra entrega, así que aparece en el historial y en los contadores en lugar de llegar al canal sin dejar rastro. El búfer solo se vacía cuando el canal confirma la entrega, así que una franja nocturna nunca se descarta por un resumen que nadie recibió.
- El resumen de 24 horas se compone y se entrega de la misma forma.
- **Las actualizaciones pendientes de optimizaciones de ProxMenux se vuelven a notificar al reiniciar el Monitor** junto con el resto de informes de actualización, así que un host con optimizaciones que nunca aplicó vuelve a mostrarlas tras una actualización o un reinicio. Cada versión se sigue anunciando una sola vez por vida del servicio.

---

## 🔐 Los tokens de API de solo lectura solo leen (reportado por [@f3rs3n](https://github.com/f3rs3n))

- **Toda acción de la API que cambia algo requiere un token de administrador completo**: controlar guests, iniciar backups y pruebas SMART, ejecutar scripts, editar el firewall, Fail2Ban o SSL, y gestionar la 2FA y los tokens de API. Un token de solo lectura sigue leyendo paneles y métricas, y la sesión de la interfaz funciona como antes.
- **Leer los datos de salud requiere un token una vez configurada la autenticación**, y cada ruta del Monitor de Salud que cambia algo requiere un token de administrador completo. `/api/system-info` sigue siendo pública para sondas externas como Uptime Kuma.
- **Abrir una terminal del Monitor y desactivar la autenticación requieren un token de administrador completo.** Tanto la ruta del ticket de terminal como el endpoint que desactiva la autenticación están protegidos por la misma comprobación de ámbito de administrador que usan las demás rutas privilegiadas, y el WebSocket de la terminal sigue aceptando solo un ticket nuevo de un solo uso — que ahora se emite exclusivamente a quien llama con permisos de administrador completo.
- **Leer en claro una credencial guardada también requiere un token de administrador completo.** La página de ajustes enmascara todos los secretos guardados, y la única ruta que devuelve un valor — el botón del ojo junto a un campo — está protegida de la misma forma. Un token de solo lectura emitido para una integración de monitorización no llega a ninguno de ellos: el token de GitHub, el token del bot de Telegram, la contraseña del correo, las claves de los proveedores de IA, el webhook de Discord. Un inicio de sesión lleva implícito el administrador completo, así que el botón se comporta como antes para quien usa la interfaz.
- **El diálogo de tokens de API pregunta ahora qué ámbito crear.** Solo lectura es el valor predeterminado y basta para paneles y métricas; administrador completo está para las integraciones que manejan la Actions API, y el diálogo dice claramente a qué puede llegar cada uno.
- **La tarjeta API de GitHub indica el token que necesita**: ese token solo sirve para aumentar el límite anónimo de peticiones al comprobar las versiones upstream de las aplicaciones registradas, y cada llamada hecha con él lee datos públicos, así que basta con un token fine-grained con acceso de solo lectura a repositorios públicos y sin permisos de cuenta.

---

## 🐳 Aplicaciones Docker — una identidad, un estado de actualización

- **Las aplicaciones que se ejecutan dentro de Docker se pueden registrar en la pestaña App** con su propio nombre, logotipo, enlaces web y versión instalada, mientras sus actualizaciones siguen ligadas a la imagen Docker. Ya no aparecen dos veces en Actualizaciones: Portainer, Arcane y sus equivalentes conservan su entrada en App, y la fila de la imagen lleva las versiones.
- **Las versiones disponibles se pueden leer de los metadatos de la imagen** en Docker Hub, GHCR y otros registros compatibles cuando la imagen publica una etiqueta de versión utilizable — que describe lo que instalaría la etiqueta seleccionada, no necesariamente la última release upstream. La detección por digest sigue disponible cuando no se puede leer ninguna etiqueta.
- **Las versiones instaladas siguen la imagen que usa realmente el contenedor**, también tras una recreación o cuando una imagen descargada todavía no se ha aplicado, y los alias de imagen se emparejan con la referencia configurada de la carga de trabajo.
- Los metadatos de imagen se resuelven en segundo plano sin retrasar el inventario, y App y Actualizaciones comparten el resultado.

Gracias a [@byGarcia](https://github.com/byGarcia) por la implementación, los detectores verificados y las pruebas detalladas en [PR #337](https://github.com/MacRimi/ProxMenux/pull/337) y [PR #338](https://github.com/MacRimi/ProxMenux/pull/338), a partir de la colaboración en la [discusión #206](https://github.com/MacRimi/ProxMenux/discussions/206).

### Enlaces web de Docker en la pestaña App

- **El inventario de VM y LXC sigue disponible mientras se cargan los datos de Docker.** Un inventario de Docker puede existir antes de que se cargue su registro opcional de aplicaciones, y ese estado es ahora una lista de aplicaciones vacía y no una lista de guests vacía.
- **Las cargas de trabajo Docker detenidas conservan sus enlaces registrables.** El descubrimiento lee la configuración persistente de puertos publicados de un contenedor cuando el mapeo en vivo está vacío, así que un servicio Compose detenido como HandBrake, MakeMKV o MKVToolNix conserva su nombre detectado y su puerto del host listos para registrarse.
- **Los LXC con Docker conservan todos los candidatos útiles**: los mapeos con nombre conservan su aplicación, su icono y sus puertos publicados, mientras que los puertos en escucha que no pertenecen a ningún mapeo — contenedores con red del host, servicios nativos en el mismo LXC — siguen disponibles como sugerencias de un clic, sin duplicar un puerto que ya cubre un mapeo con nombre.
- **Un enlace detectado que se añade se queda añadido.** La inserción del enlace y la respuesta diferida de la categoría del catálogo actualizan el editor por separado, así que la consulta de categoría ya no puede restaurar un estado anterior a la inserción.
- El descubrimiento sigue siendo solo una sugerencia: tú eliges qué puertos publicados exponen realmente una interfaz web y guardas solo esos.

---

## 🖥 ProxMenux Monitor

- **El nombre del nodo en la cabecera abre otros Monitores**: los nodos del clúster, los servidores PBS configurados y los nodos añadidos a mano, cada uno con su estado. Cada Monitor mantiene su propio inicio de sesión. Al llegar desde otro, se ofrece, en un solo diálogo, añadirlo junto con los Monitores que enlaza, así que tras visitar cada nodo una vez todos los Monitores pueden llegar a todos. Un Proxmox Backup Server sin Monitor se muestra como su interfaz web, un PBS instalado en el propio nodo se abre en la dirección en uso, y el formulario de nodos sigue el estilo de modo de edición de los demás formularios.
- **La terminal de un contenedor en el que no se puede entrar dice por qué** y se cierra: una imagen que no tiene shell, como la de PeaNUT, remite a su pestaña Registros, y un contenedor detenido muestra el motivo que da Proxmox.
- **Las terminales web envían Ctrl+D desde su menú Ctrl**, lo que termina un texto pegado en la terminal, como un archivo Compose o un oci-compose en OCI manager Apps, también desde un móvil o una tableta. Un solo Ctrl+D termina el pegado, también justo después de su última línea.
- **Una VM o un LXC editados desde Proxmox muestran sus ajustes actuales** la siguiente vez que se abre su modal: inicio al arrancar, etiquetas, núcleos, memoria, red y puntos de montaje.
- **Un LXC cambiado fuera del Monitor muestra sus datos actuales** ([PR #441](https://github.com/MacRimi/ProxMenux/pull/441), aportado por [@Vaso73](https://github.com/Vaso73)): una dirección DHCP nueva, un ajuste editado en Proxmox mientras su modal está abierto y el sistema operativo de un contenedor restaurado o reinstalado. La pestaña Actualizaciones marca como desactualizado un resultado de hace más de 48 horas, y la tarjeta sigue mostrando el número de actualizaciones pendientes.
- **Un contenedor o una VM que se eliminan se llevan su pestaña App**: se olvidan sus aplicaciones registradas y sus actualizaciones programadas, también si se eliminó con el Monitor parado, así que un contenedor nuevo que reutiliza el VMID empieza vacío. Una actualización de OCI, que recrea su propio contenedor, las conserva.
- **Actualizar un LXC detenido conserva su resultado** ([PR #447](https://github.com/MacRimi/ProxMenux/pull/447), aportado por [@Vaso73](https://github.com/Vaso73)): sus paquetes y aplicaciones se leen antes de volver a detenerlo, así que la pestaña Actualizaciones muestra lo que se instaló y lo que sigue pendiente. Una ejecución que no llegó a arrancar el contenedor conserva el resultado anterior.
- **La actualización de un LXC sigue en marcha aunque termine la sesión del navegador** ([PR #527](https://github.com/MacRimi/ProxMenux/pull/527), aportado por [@Vaso73](https://github.com/Vaso73)): la actualización se ejecuta como un trabajo del Monitor, así que cerrar o recargar la página no la detiene, y al volver a iniciar sesión se muestra su salida desde donde iba. Ctrl+C sigue cancelándola.
- **Comprobar e instalar paquetes de un LXC son pasos separados** ([PR #448](https://github.com/MacRimi/ProxMenux/pull/448), aportado por [@Vaso73](https://github.com/Vaso73)): Comprobar paquetes del sistema actualiza los índices de paquetes de un contenedor en marcha y cuenta lo que está pendiente sin instalar nada, e instalar requiere una comprobación correcta reciente. A un contenedor detenido se le pide arrancarlo primero, y conserva su último resultado con su fecha.
- **Una actualización programada deja detenido un LXC detenido** ([PR #456](https://github.com/MacRimi/ProxMenux/pull/456), aportado por [@Vaso73](https://github.com/Vaso73)): la ejecución se omite y la pestaña Actualizaciones indica el motivo, mientras el contenedor sigue detenido y después. Una actualización iniciada a mano sigue arrancándolo.
- **Buscar aplicaciones reconoce las aplicaciones instaladas a mano en un LXC** ([PR #492](https://github.com/MacRimi/ProxMenux/pull/492), aportado por [@Vaso73](https://github.com/Vaso73)): los servicios de systemd y OpenRC, los procesos y los puertos en escucha de programas en `/opt`, `/srv`, `/usr/local` o un directorio personal se proponen con su evidencia y su versión, y se registran tras confirmarlos en el editor.
- **JDownloader se abre por HTTPS y Prowlarr muestra su dirección de primer arranque** ([PR #506](https://github.com/MacRimi/ProxMenux/pull/506), aportado por [@Vaso73](https://github.com/Vaso73)), tal como los sirven sus imágenes.
- **Los backups en modo snapshot de las aplicaciones OCI funcionan en ZFS** ([PR #514](https://github.com/MacRimi/ProxMenux/pull/514), aportado por [@jcastro](https://github.com/jcastro)): los archivos que trae una imagen donde se monta un volumen de datos se guardan aparte dentro del contenedor, para que ZFS pueda montar cada snapshot durante un vzdump. Se conservan, nunca se eliminan, también tras una actualización o una recreación.
- **Las aplicaciones OCI arrancan tras una restauración directa de Proxmox** ([PR #507](https://github.com/MacRimi/ProxMenux/pull/507), aportado por [@Vaso73](https://github.com/Vaso73)): el `lost+found` vacío que crea una restauración en cada volumen de datos se elimina antes de que arranque la aplicación, también cuando ProxMenux recupera un contenedor en marcha.
- **El menú OCI muestra qué aplicaciones tienen una actualización y actualiza las seleccionadas** ([PR #504](https://github.com/MacRimi/ProxMenux/pull/504), aportado por [@jcastro](https://github.com/jcastro)): «Buscar actualizaciones» consulta a ProxMenux Monitor, que comprueba todas las aplicaciones a la vez y guarda el resultado que muestra la pestaña App; cada actualización seleccionada pasa por la revisión, el backup y la recuperación habituales, una tras otra, con el número de cada una en pantalla mientras se comprueba su contenedor.
- **El editor de App encuentra el icono real de una aplicación local** ([PR #503](https://github.com/MacRimi/ProxMenux/pull/503), aportado por [@Vaso73](https://github.com/Vaso73)): «Buscar icono» lee el puerto web elegido dentro del contenedor en marcha, desde la propia red del contenedor, y guarda una copia saneada que se sigue mostrando mientras el contenedor está detenido. La imagen la decodifica un proceso sin privilegios.
- **Buscar aplicaciones también muestra los contenedores Docker con puertos publicados** ([PR #505](https://github.com/MacRimi/ProxMenux/pull/505), aportado por [@Vaso73](https://github.com/Vaso73)): cada uno se puede registrar con su dirección web y su esquema ya rellenados, y registrarlo nunca configura actualizaciones.
- **Buscar aplicaciones en un LXC detenido dice por qué no puede buscar** ([PR #501](https://github.com/MacRimi/ProxMenux/pull/501), aportado por [@Vaso73](https://github.com/Vaso73)): la búsqueda necesita el contenedor en marcha, y se conservan las tarjetas y la evidencia encontradas antes.
- **Los botones de encendido de las VM y los LXC terminan cuando termina Proxmox** ([PR #449](https://github.com/MacRimi/ProxMenux/pull/449), aportado por [@Vaso73](https://github.com/Vaso73)): iniciar, apagar, reiniciar y parar siguen su tarea de Proxmox, también en los guests gestionados por HA, y el guest queda libre para otras acciones cuando termina.
- **La búsqueda de VM y LXC encuentra un contenedor por cualquiera de sus direcciones** ([PR #385](https://github.com/MacRimi/ProxMenux/pull/385), aportado por [@Vaso73](https://github.com/Vaso73)), y la tarjeta muestra cuántas más tiene.
- **Las actualizaciones disponibles en la vista general siguen al host** ([#359](https://github.com/MacRimi/ProxMenux/issues/359), reportado por [@ash34](https://github.com/ash34)), se hayan instalado los paquetes de la forma que sea.
- **El log de actualización de Proxmox dice qué se actualizó** ([#358](https://github.com/MacRimi/ProxMenux/issues/358), reportado por [@ash34](https://github.com/ash34)), y la lista de paquetes se muestra antes de aceptar la actualización.
- **Un aviso de montaje remoto descartado deja de contar en el estado de salud** ([PR #453](https://github.com/MacRimi/ProxMenux/pull/453), aportado por [@wolly6973](https://github.com/wolly6973)): un montaje NFS/CIFS obsoleto o de solo lectura, en el host o dentro de un LXC, se puede descartar desde su fila en Salud, y el estado general vuelve a ser correcto.
- **Los contenedores Docker anclados por digest se mantienen en el inventario** ([#206](https://github.com/MacRimi/ProxMenux/discussions/206), reportado por [@byGarcia](https://github.com/byGarcia)), marcados como *Anclada a un digest* y sin que se les ofrezca nunca una actualización.
- **LazyLibrarian y PeaNUT se incorporan al catálogo de aplicaciones LXC** (con [@pdafoto](https://github.com/pdafoto)); LazyLibrarian es la primera entrada con seguimiento por commit.
- **El nombre del nodo se lee sin esperar a la API de Proxmox** ([#438](https://github.com/MacRimi/ProxMenux/issues/438), reportado por [@sponger544](https://github.com/sponger544)), en el Monitor y en su comprobación de almacenamiento, así que a un host en el que `pvesh` responde despacio no se le pregunta en cada petición.
- **Secure Gateway muestra el mismo estado de actualización** en la página Seguridad y en la pestaña Actualizaciones de su contenedor.
- **Escribir un número en la terminal de un script mantiene la sesión abierta.**
- **El umbral RAM Crítico definido en Ajustes se aplica a la comprobación de RAM.**
- **`/api/health` informa de la versión instalada de ProxMenux**, y las métricas de disco de Prometheus se exportan en bytes, como indican sus nombres.
- **Un backup iniciado desde una VM o un LXC notifica según los ajustes de notificaciones**, igual que cualquier otro backup; su diálogo ya no tiene un menú de notificaciones propio.
- **Cada canal de notificaciones conserva su propia reescritura por IA**, y un correo detallado adjunta el mensaje original solo cuando la IA lo ha reescrito.

### 🛠 Selección explícita del actualizador de aplicaciones (comentarios de [@SystemIdleProcess](https://github.com/MacRimi/ProxMenux/discussions/306))

- **Registrar una aplicación ya no activa un actualizador por ti.** Elige y guarda **Helper-Scripts** o **Comando personalizado** antes de ejecutar una actualización; el seguimiento de versiones es independiente de esa elección.
- Cada aplicación tiene su propia elección, también en los LXC con varias aplicaciones, y un comando personalizado sustituye al helper de esa aplicación en lugar de ejecutarse ambos.
- **Al editar se muestra el comando que se ejecutará realmente** — el lanzador detectado o tu comando personalizado guardado. Modificar un lanzador del helper cambia a Comando personalizado, para que tus cambios se usen en las ejecuciones manuales, en bloque y programadas; dejarlo sin tocar mantiene el método oficial.
- **Una descarga del actualizador fallida o vacía se detiene antes de la ejecución**, así que un comando de shell vacío ya no puede notificarse como una actualización correcta.
- Los diálogos de información explican ambas opciones, enlazan a la documentación y al código fuente de cada aplicación e incluyen ejemplos para adaptar — que nunca rellenan ni ejecutan nada por sí mismos.

### 🔍 Lista de VM y LXC — búsqueda instantánea y filtro de actualizaciones ([PR #334](https://github.com/MacRimi/ProxMenux/pull/334), aportado por [@Vaso73](https://github.com/Vaso73))

- **Un cuadro de búsqueda que coincide con el nombre, el ID, el tipo de guest, las etiquetas, la nota de PVE, la dirección IP y los nombres de las aplicaciones registradas.** Varios términos acotan juntos y la coincidencia ignora los acentos, así que `nuria` encuentra `Núria` y `virtualny` encuentra `virtuálny`.
- **Un filtro Actualizaciones** aísla los LXC con trabajo pendiente — los paquetes del sistema operativo, las aplicaciones registradas y las imágenes Docker cuentan para su insignia — y su estado se recuerda por dispositivo.
- **La búsqueda por tipo de guest funciona en todos los idiomas del Monitor**: `contenedor`, `conteneur`, `contenitore`, `contêiner`, `kontajner` y `Container` encuentran todos los LXC del nodo.

### 🗂 Puntos de montaje de LXC — destinos escritos con barra final ([PR #336](https://github.com/MacRimi/ProxMenux/pull/336), aportado por [@Vaso73](https://github.com/Vaso73))

- **Un bind mount configurado como `mp=/path/` se reconoce como montado.** Proxmox acepta la barra final mientras que la tabla de montajes del contenedor informa de la ruta sin ella; ahora ambas formas de escribirla corresponden al mismo punto de montaje. La ruta se muestra en pantalla exactamente como está escrita en la configuración del contenedor.
- La misma coincidencia se aplica a la detección ad hoc, así que un montaje configurado ya no aparece como uno no gestionado creado dentro del contenedor.

### 🔎 Detección de versiones de aplicaciones LXC — detectores verificados en ejecución ([PR #332](https://github.com/MacRimi/ProxMenux/pull/332), aportado por [@Vaso73](https://github.com/Vaso73))

- **Un conjunto de sustituciones integrado viaja dentro del Monitor** con detectores probados en contenedores reales, y tiene prioridad sobre el catálogo remoto. A propósito no se descarga en remoto, para que un Monitor instalado no pueda traer una entrada más antigua que resucite un marcador obsoleto sobre un detector ya verificado.
- **Los marcadores heredados del helper pasan a ser un fallback** en lugar de desaparecer, así que los contenedores instalados con estructuras antiguas conservan una fuente de versión válida, mientras que las instalaciones nuevas leen el binario, el paquete o el archivo de la propia aplicación.
- **Traefik** es la primera aplicación incorporada al nuevo conjunto, y **Changedetection.io** se incorpora al catálogo en este ciclo (sugerido por [@SystemIdleProcess](https://github.com/SystemIdleProcess) en la [discusión #306](https://github.com/MacRimi/ProxMenux/discussions/306)).
- Una actualización correcta con comando personalizado marca la versión informada como no verificada, así que la actualización de datos que sigue vuelve a leer la versión real en lugar de reafirmar la antigua.

### 📦 Actualizaciones de paquetes de LXC legibles ([#342](https://github.com/MacRimi/ProxMenux/issues/342), reportado por [@ash34](https://github.com/ash34))

- **Los nombres de paquete ya no se sacrifican por las largas cadenas de versión de Debian.** Cada paquete pendiente conserva su nombre completo en su propia línea, seguido de las versiones instalada y disponible en columnas separadas y del mismo tamaño.
- Los nombres largos y los identificadores de versión se ajustan dentro del panel en lugar de cortarse o desbordarse, y el marcador de seguridad sigue junto a su paquete.

### 🔐 Cambio de contraseña con autenticación de dos factores

- **Cambiar la contraseña del Monitor funciona con y sin 2FA activada.** Con la autenticación de dos factores activada, el formulario pide el código actual del autenticador o un código de respaldo y lo envía con el cambio. Los campos que faltan o no son válidos se rechazan como errores de validación.
- Una pestaña del navegador ya abierta puede completar igualmente un cambio de contraseña después de actualizar el Monitor.

### 🐍 Runtime de Python portable para HTTPS y WebSockets ([#331](https://github.com/MacRimi/ProxMenux/issues/331), reportado por [@f3rs3n](https://github.com/f3rs3n))

- La AppImage del Monitor lleva runtimes aislados de gevent tanto para CPython 3.11 (Proxmox VE 8) como para CPython 3.13 (Proxmox VE 9), y `AppRun` selecciona el árbol correspondiente a partir del intérprete del host antes de arrancar Flask — con lo que se recupera el servidor HTTPS/WSS de gevent previsto en todas las generaciones de Proxmox VE compatibles.
- Las dependencias nativas se fijan y se empaquetan de forma determinista, y cada compilación importa la pila integrada con intérpretes 3.11 y 3.13 reales antes de publicarse.

### 📊 Métricas históricas compartidas en hosts más lentos (reportado por Rafael Fernández Díez)

- Las gráficas de CPU, memoria y red comparten una sola consulta en curso por intervalo de tiempo, con la vista predeterminada de 24 horas precargada y un presupuesto limitado por consulta.
- Un fallo temporal conserva la última instantánea válida con su hora de obtención y un aviso traducido de datos desactualizados, y las gráficas se recuperan solas sin sustituir un intervalo más reciente por una respuesta más antigua.

### 🔄 Versiones de aplicaciones coherentes entre App y Actualizaciones (reportado por Nicolas Ortuzar)

- Las aplicaciones LXC registradas usan una única instantánea compartida y versionada en archivo para la pestaña App, Actualizaciones y la caché del modal, así que la pestaña App ya no puede mostrar una versión disponible o una fecha de comprobación más antigua que la notificación que acabas de recibir.
- Las tarjetas de App abiertas reciben los cambios de estado de versión a través del flujo de datos existente, sin nuevos sondeos, y una actualización en segundo plano no toca los campos del editor sin guardar.

---

## 📦 Instalador, actualizaciones y post-instalación

- **El instalador muestra sus pasos, no la salida de apt**, y un host sin suscripción se instala sin errores de apt en pantalla. Las declaraciones de repositorio duplicadas se comentan.
- **Las comprobaciones de dependencias conservan los repositorios de Proxmox configurados** ([PR #407](https://github.com/MacRimi/ProxMenux/pull/407), aportado por [@f3rs3n](https://github.com/f3rs3n)): el cambio a no-subscription se ofrece, no se aplica, y queda registrado en Audit & Report.
- **pigz sigue funcionando tras una actualización de gzip** ([PR #414](https://github.com/MacRimi/ProxMenux/pull/414), [PR #415](https://github.com/MacRimi/ProxMenux/pull/415), aportado por [@pbr85](https://github.com/pbr85)): gzip se desvía en lugar de sustituirse, y se aplica su nivel de compresión. Los helpers del registro informan de una copia que no se puede escribir ([PR #417](https://github.com/MacRimi/ProxMenux/pull/417), [PR #418](https://github.com/MacRimi/ProxMenux/pull/418)).
- **La personalización de Bashrc nunca pierde lo que ya hay** ([PR #515](https://github.com/MacRimi/ProxMenux/pull/515), aportado por [@f3rs3n](https://github.com/f3rs3n)): una nueva ejecución deja como están los bloques incompletos o anidados, y el archivo nuevo sustituye al antiguo en un solo paso, así que una escritura fallida lo deja intacto.
- **Cada optimización se describe por lo que hace** ([PR #517](https://github.com/MacRimi/ProxMenux/pull/517), aportado por [@f3rs3n](https://github.com/f3rs3n)): Log2RAM, kexec, AMD, el guest agent y los límites de backup ya no prometen lo que sus funciones no ofrecen.
- **Una VM solo se crea a partir de una ISO completa** ([PR #458](https://github.com/MacRimi/ProxMenux/pull/458), aportado por [@f3rs3n](https://github.com/f3rs3n)): la imagen y los drivers VirtIO solo se publican una vez descargados por completo, una descarga fallida se detiene antes de crear la VM, y las imágenes de Debian 13, Rockstor y OpenMediaVault apuntan a sus fuentes actuales.
- **Los loaders de Synology vuelven a descargarse y desempaquetarse** ([PR #459](https://github.com/MacRimi/ProxMenux/pull/459), aportado por [@f3rs3n](https://github.com/f3rs3n)): el selector de M-shell toma la imagen de Alpine que proporciona ahora el autor, y una descarga o extracción fallida se detiene antes de crear la VM, conservando la imagen anterior.
- **FygoOS se incorpora a los sistemas NAS de Crear VM.** ProxMenux descarga el último instalador publicado en fygonas.com y prepara la VM con el mismo asistente que TrueNAS u OpenMediaVault: UEFI sin claves de Secure Boot, el plan de almacenamiento y la GPU opcional.
- **Los instaladores de VM Cloud-Init de Helper-Scripts vuelven a funcionar** ([PR #457](https://github.com/MacRimi/ProxMenux/pull/457), aportado por [@f3rs3n](https://github.com/f3rs3n)): Arch Linux, Debian y Ubuntu usan los scripts mantenidos, que preguntan ellos mismos por la versión, y una descarga fallida se detiene con un error antes de ejecutar nada.
- **Una actualización del sistema detenida por un repositorio de otra versión de Proxmox lo indica**: el mensaje dice qué repositorio de Proxmox VE o Ceph es de otra suite de Debian, en qué archivo, y que se desactiva en Node > Updates > Repositories.
- **La actualización de PVE 8 → 9 se detiene cuando el plan eliminaría `proxmox-ve`** ([PR #349](https://github.com/MacRimi/ProxMenux/pull/349), aportado por [@f3rs3n](https://github.com/f3rs3n)), y una actualización fallida de los índices se notifica como tal.
- **La post-instalación lee la memoria del host en cualquier idioma** ([#353](https://github.com/MacRimi/ProxMenux/issues/353), reportado por [@linux-fertxo](https://github.com/linux-fertxo)), y Log2RAM 1.6 calcula su tamaño a partir de ella.
- **Log2RAM 1.7 conserva los registros más recientes del journal** (reportado por [@f3rs3n](https://github.com/f3rs3n)). Su sincronización ya no deja un archivo antiguo de journal activo en disco, así que tras un reinicio journald empieza una secuencia nueva y elimina primero sus archivos más antiguos. A los hosts con Log2RAM se les ofrece la actualización; surte efecto a partir del siguiente reinicio.
- **Una actualización de varias optimizaciones muestra solo sus pasos**, sea cual sea el flujo de post-instalación del que procede cada una.
- **La post-instalación automática ajusta los bridges del firewall después de las reglas udev de systemd**, como hace la personalizable (aportado por [@Vaso73](https://github.com/Vaso73)). A los hosts con la optimización de red se les ofrece la actualización.
- **Un perfil de swap ZRAM en la post-instalación personalizable** ([PR #450](https://github.com/MacRimi/ProxMenux/pull/450), aportado por [@phyrexia](https://github.com/phyrexia)): un swap comprimido en RAM, de una décima parte de su tamaño, que se usa antes que el swap en disco. No toca ninguna otra configuración de ZRAM, se puede revertir desde Desinstalar optimizaciones, y la tarjeta Memoria del Monitor muestra su uso y su ratio de compresión.
- **Figurine 2.1.1 instala la compilación correspondiente al host** ([PR #465](https://github.com/MacRimi/ProxMenux/pull/465), aportado por [@jcastro](https://github.com/jcastro)): amd64, arm64 o ARMv7. A los hosts con Figurine se les ofrece la actualización.
- **Fastfetch conserva sus módulos del sistema en las versiones actuales** ([PR #355](https://github.com/MacRimi/ProxMenux/pull/355), aportado por [@f3rs3n](https://github.com/f3rs3n)).
- **La actualización de Proxmox VE 8 a 9 mantiene los guests en marcha mientras prepara el host** y se detiene si la actualización de Proxmox VE 8 falla o se cancela, antes de mover ningún repositorio a Trixie. Sin suscripción, el repositorio enterprise que pve-manager 9 añade durante la actualización se deja desactivado. La opción desatendida inicia la actualización, y el modo interactivo instala grub-efi-amd64 sin quedarse esperando una pregunta oculta.
- **Desinstalar ProxMenux no deja nada en su directorio de instalación**, y Mostrar información de versión cuenta como instalado el jq instalado desde GitHub. En español, el canal de publicación se llama «canal de versiones».
- **El menú de ayuda añade `qm unlock` y `pct unlock`**, y elegir la opción de usuarios de CT ya no vuelve a ejecutar el comando anterior.
- **Se traducen los textos de menú con un espacio al principio o al final**, como las preguntas y la opción de volver del menú de ayuda, en todos los scripts.
- **Los comandos de almacenamiento del menú de ayuda buscan las exportaciones de un servidor NFS** con un comando `pvesm scan nfs` válido, y `pveupgrade` se describe como la actualización interactiva de paquetes que inicia.
- **Desinstalar las optimizaciones de la post-instalación elimina los límites de archivos abiertos que estableció**, en systemd y en el perfil de root, y la comprobación de Log2RAM se ejecuta cada 10 minutos con prioridad baja en los dos modos de post-instalación.
- **Añadir una GPU a una VM muestra los dispositivos que comparten su grupo IOMMU** cuando incluye dispositivos de otro slot, que la VM recibe junto con la GPU, antes del resumen.
- **El instalador de NVIDIA conserva el estado del parche NVENC del driver instalado**, así que el menú de versiones reconoce un driver parcheado.
- **Las correcciones para AMD indican cuándo una CPU no las necesita** ([#519](https://github.com/MacRimi/ProxMenux/issues/519), reportado por [@rollingafull](https://github.com/rollingafull)): un procesador AMD que no es EPYC ni Ryzen se reconoce como AMD y se deja sin cambios, con un mensaje que lo indica.

### 🧰 Migración segura de las personalizaciones históricas de Bashrc ([#328](https://github.com/MacRimi/ProxMenux/issues/328), reportado por [@f3rs3n](https://github.com/f3rs3n))

- La personalización de Bashrc migra el bloque exacto sin marcadores que escribían ProxMenux v1.1.3 y anteriores — y la variante histórica que escribía sus marcadores de forma literal — a un único bloque canónico, en lugar de añadir una segunda copia del prompt, de los ajustes del historial y de los alias.
- La detección exige la firma completa de ProxMenux y deja intactos los rangos de marcadores incompletos, así que nunca se eliminan personalizaciones ajenas. La ruta de prompt corta o completa elegida se mantiene tras la migración, y la sustitución atómica conserva los permisos y el propietario originales.

### 🛡 Log2RAM se actualiza sin interrumpir el journal activo ([#327](https://github.com/MacRimi/ProxMenux/issues/327), reportado por [@f3rs3n](https://github.com/f3rs3n))

- Las instalaciones existentes usan una migración de ProxMenux en su sitio en lugar de volver a ejecutar el instalador upstream, cuya ruta de reinstalación elimina los dos directorios de respaldo y deja temporalmente journald sin su montaje activo de `/var/log`.
- La actualización conserva la configuración, el intervalo de sincronización, el montaje tmpfs activo y los servicios en marcha, y sustituye solo los archivos que gestiona ProxMenux. Las instalaciones nuevas aplazan la activación al reinicio que ya pide el flujo de post-instalación.

### 🌀 Las preguntas de la post-instalación aparecen en su propia línea

- Cada paso cierra su indicador de progreso antes de dibujar la siguiente pregunta o menú, así que una pregunta como la elección de instalar Log2RAM se muestra en una línea limpia en lugar de sobre un indicador que sigue girando.

---

## 🌍 Idiomas y redacción

- **Los mensajes dicen exactamente lo que ha pasado** (aportado por [@f3rs3n](https://github.com/f3rs3n)). Una revisión de los menús y de los mensajes de backup, almacenamiento, Samba, Rclone, programador y OCI para que cada uno sea una frase completa que se pueda traducir entera y que afirme solo lo que se ha verificado: [PR #363](https://github.com/MacRimi/ProxMenux/pull/363), [PR #364](https://github.com/MacRimi/ProxMenux/pull/364), [PR #367](https://github.com/MacRimi/ProxMenux/pull/367), [PR #368](https://github.com/MacRimi/ProxMenux/pull/368), [PR #369](https://github.com/MacRimi/ProxMenux/pull/369), [PR #370](https://github.com/MacRimi/ProxMenux/pull/370), [PR #371](https://github.com/MacRimi/ProxMenux/pull/371), [PR #375](https://github.com/MacRimi/ProxMenux/pull/375), [PR #384](https://github.com/MacRimi/ProxMenux/pull/384), [PR #389](https://github.com/MacRimi/ProxMenux/pull/389), [PR #390](https://github.com/MacRimi/ProxMenux/pull/390), [PR #397](https://github.com/MacRimi/ProxMenux/pull/397), [PR #400](https://github.com/MacRimi/ProxMenux/pull/400), [PR #401](https://github.com/MacRimi/ProxMenux/pull/401).
- **Descripciones de los comandos de terminal en todos los idiomas** ([PR #351](https://github.com/MacRimi/ProxMenux/pull/351), [PR #354](https://github.com/MacRimi/ProxMenux/pull/354), aportado por [@f3rs3n](https://github.com/f3rs3n); [PR #362](https://github.com/MacRimi/ProxMenux/pull/362), aportado por [@Vaso73](https://github.com/Vaso73)).
- **El italiano** ([PR #422](https://github.com/MacRimi/ProxMenux/pull/422), [PR #424](https://github.com/MacRimi/ProxMenux/pull/424), [PR #426](https://github.com/MacRimi/ProxMenux/pull/426), [PR #429](https://github.com/MacRimi/ProxMenux/pull/429), [PR #432](https://github.com/MacRimi/ProxMenux/pull/432), [PR #437](https://github.com/MacRimi/ProxMenux/pull/437), [PR #516](https://github.com/MacRimi/ProxMenux/pull/516), [PR #522](https://github.com/MacRimi/ProxMenux/pull/522), aportado por [@f3rs3n](https://github.com/f3rs3n)) **y el eslovaco** ([PR #391](https://github.com/MacRimi/ProxMenux/pull/391), [PR #396](https://github.com/MacRimi/ProxMenux/pull/396), [PR #430](https://github.com/MacRimi/ProxMenux/pull/430), [PR #431](https://github.com/MacRimi/ProxMenux/pull/431), [PR #436](https://github.com/MacRimi/ProxMenux/pull/436), aportado por [@Vaso73](https://github.com/Vaso73)) cubren todo lo nuevo de esta versión, escritos por personas que los hablan.
- **Eslovaco de todo lo nuevo, en el Monitor y en la terminal** ([PR #508](https://github.com/MacRimi/ProxMenux/pull/508), [PR #509](https://github.com/MacRimi/ProxMenux/pull/509), [PR #510](https://github.com/MacRimi/ProxMenux/pull/510), [PR #511](https://github.com/MacRimi/ProxMenux/pull/511), [PR #512](https://github.com/MacRimi/ProxMenux/pull/512), [PR #513](https://github.com/MacRimi/ProxMenux/pull/513), aportado por [@Vaso73](https://github.com/Vaso73)): conexiones y estado de PBS, nodos enlazados, backup del host, ZRAM y post-instalación de PBS, OCI manager, el editor de aplicaciones y el visor del código fuente de las optimizaciones. Sus errores se muestran en el idioma de quien los lee, una actualización o modificación OCI cancelada dice que se ha cancelado, y los mismos textos están completos en los otros seis idiomas.
- **El alemán del Monitor revisado por un hablante nativo** ([PR #455](https://github.com/MacRimi/ProxMenux/pull/455), aportado por [@detlefs](https://github.com/detlefs)): términos mal traducidos corregidos y redacción coherente en toda la interfaz.
- **Una traducción que existe nunca se sustituye.** Las compilaciones de traducciones solo escriben donde no hay nada, mantienen las listas como listas y protegen los nombres que no son palabras: `nouveau`, `initramfs`, `vfio-pci`, los nombres de las versiones de Debian y el resto.
- **El sueco se puede elegir al instalar ProxMenux, y todas las traducciones mantienen intactos los comandos y los nombres** ([PR #475](https://github.com/MacRimi/ProxMenux/pull/475), aportado por [@jcastro](https://github.com/jcastro)): una comprobación offline rechaza una traducción que cambie un comando, una ruta, una variable o un marcador de posición, en los menús y en la documentación, y los textos que lo hacían se corrigieron en todos los idiomas.
- **Etiquetas del Monitor corregidas en alemán, sueco, portugués y francés**: el campo Puerto, los botones de 2FA, el nombre de los códigos de respaldo y las palabras del portugués europeo para nombre de usuario, contraseña y forzar la parada.
- **El español del Monitor y de los menús sigue un mismo estilo**: se trata al lector de *tú*, los botones y las opciones de menú usan el infinitivo y el vocabulario es el de España (*pulsar*, *introducir*, *añadir*, la tecla *Intro*). Backup, snapshot, host, pool y slot se mantienen en inglés, y se corrigieron varios textos mal traducidos. La guía para traductores lo describe.
- **El español de los menús y del catálogo OCI se reescribió a mano**, y las 28 categorías del catálogo están escritas a mano en todos los idiomas.
- **Los conjuntos de pruebas offline cubren todos los idiomas incluidos** ([PR #380](https://github.com/MacRimi/ProxMenux/pull/380), [PR #381](https://github.com/MacRimi/ProxMenux/pull/381), [PR #383](https://github.com/MacRimi/ProxMenux/pull/383), aportado por [@f3rs3n](https://github.com/f3rs3n)).
- **El Monitor está completo en eslovaco**, Audit & Report incluido ([PR #329](https://github.com/MacRimi/ProxMenux/pull/329), [PR #330](https://github.com/MacRimi/ProxMenux/pull/330), [PR #344](https://github.com/MacRimi/ProxMenux/pull/344), [PR #345](https://github.com/MacRimi/ProxMenux/pull/345), aportado por [@Vaso73](https://github.com/Vaso73)). Las categorías de aplicaciones se traducen para mostrarlas mientras los valores propios del catálogo no se tocan para el filtrado, así que la búsqueda coincide con cualquiera de los dos que escribas.
- **Se traducen los textos restantes del panel y de los menús** ([PR #470](https://github.com/MacRimi/ProxMenux/pull/470), aportado por [@jcastro](https://github.com/jcastro)), y añadir un mensaje nuevo ya no rompe las pruebas de traducción ([PR #469](https://github.com/MacRimi/ProxMenux/pull/469)).
- **`host` y `cluster` se leen como tales en todos los idiomas**, tanto en las etiquetas como en la prosa, y cada idioma usa el término que su propio catálogo ya había establecido.
- **El panel de interfaces de red vuelve a contar paquetes**: los errores y los paquetes descartados se nombran para recepción y transmisión en lugar de traducirse como frases normales.
- **Los números se formatean en el idioma de quien los lee**, y el estado «en ejecución» se lee como un estado y no como la acción física de correr, en alemán, español, francés, italiano, portugués y sueco.
- Los nombres de los días de la semana en las actualizaciones programadas se resuelven correctamente, y las acciones de encendido de VM y LXC siguen la redacción en español del propio Proxmox: *Apagar* para la acción ordenada, *Parar* para la forzada.

---

## 📚 Documentación

- **La documentación de la web se revisó en las siete traducciones** ([PR #476](https://github.com/MacRimi/ProxMenux/pull/476), [PR #477](https://github.com/MacRimi/ProxMenux/pull/477), [PR #478](https://github.com/MacRimi/ProxMenux/pull/478), [PR #479](https://github.com/MacRimi/ProxMenux/pull/479), [PR #480](https://github.com/MacRimi/ProxMenux/pull/480), [PR #481](https://github.com/MacRimi/ProxMenux/pull/481), [PR #482](https://github.com/MacRimi/ProxMenux/pull/482), [PR #483](https://github.com/MacRimi/ProxMenux/pull/483), [PR #484](https://github.com/MacRimi/ProxMenux/pull/484), [PR #485](https://github.com/MacRimi/ProxMenux/pull/485), [PR #486](https://github.com/MacRimi/ProxMenux/pull/486), [PR #487](https://github.com/MacRimi/ProxMenux/pull/487), [PR #488](https://github.com/MacRimi/ProxMenux/pull/488), [PR #489](https://github.com/MacRimi/ProxMenux/pull/489), [PR #490](https://github.com/MacRimi/ProxMenux/pull/490), [PR #491](https://github.com/MacRimi/ProxMenux/pull/491), aportado por [@jcastro](https://github.com/jcastro)): páginas de instalación y de referencia, post-instalación, creación de VM, discos, compartición de almacenamiento, red, backup y restauración, seguridad, ajustes, utilidades, el Monitor, OCI manager, referencias de comandos, guías prácticas y las guías de GPU y Coral.
- **OCI manager tiene su propia documentación**: qué instala y cómo, el catálogo, las aplicaciones multicontenedor, las actualizaciones y la recuperación, el formato oci-compose y su uso desde el Monitor, con diagramas y capturas de pantalla.
- **La página de colaboradores da las gracias a las personas que hay detrás de cada versión**: quienes desarrollan, revisan, traducen y prueban ProxMenux hoy, y quienes le ayudaron a dar sus primeros pasos.

---

## 🙏 Agradecimientos

- **[@Vaso73](https://github.com/Vaso73)** — las pruebas comparativas de las aplicaciones OCI frente a sus originales de Docker y las correcciones que salieron de ellas, la reconstrucción de las aplicaciones multicontenedor a partir de su estado guardado, las notificaciones en el idioma de quien las lee, Buscar aplicaciones para servicios instalados a mano y para contenedores Docker, la búsqueda y el filtro de actualizaciones de VM y LXC, los detectores verificados en ejecución, los resultados de actualización de los contenedores detenidos y los controles de encendido que siguen su tarea de Proxmox, las fechas de revisión y la comparación de Audit & Report, las actualizaciones de LXC que siguen en marcha aunque termine la sesión, y el eslovaco completo del Monitor y de la terminal.
- **[@f3rs3n](https://github.com/f3rs3n)** — la revisión de cientos de mensajes en los menús, los backups, el almacenamiento y OCI manager, las notificaciones de backup, salud, temperatura y clúster, las salvaguardas del formateo de discos y de la restauración del host, las comprobaciones de repositorios y de actualización de PVE, los loaders de Synology, las migraciones de Bashrc y Log2RAM, el informe sobre el ámbito de los tokens de API, el runtime de Python portable, los conjuntos de pruebas y el italiano completo de esta versión.
- **[@jcastro](https://github.com/jcastro)** — ProxMenux en Proxmox Backup Server, las cuentas de registros privados de OCI manager Apps, Gestionar, ciento sesenta y siete aplicaciones curadas del catálogo ([PR #520](https://github.com/MacRimi/ProxMenux/pull/520), [PR #521](https://github.com/MacRimi/ProxMenux/pull/521), [PR #524](https://github.com/MacRimi/ProxMenux/pull/524), [PR #525](https://github.com/MacRimi/ProxMenux/pull/525), [PR #526](https://github.com/MacRimi/ProxMenux/pull/526)), la comprobación de la instalación que rearranca la vigilancia ([PR #529](https://github.com/MacRimi/ProxMenux/pull/529)), Modificar y Actualizar más rápidos, Modificar aplicado al contenedor en marcha, la búsqueda de actualizaciones desde el menú OCI, los backups en modo snapshot en ZFS, la conservación de las etiquetas de Proxmox entre operaciones, Figurine para todas las arquitecturas, la guía de Slack y Matrix para Apprise, la retención de los almacenamientos de backups, la eliminación de backups de guests, las comprobaciones de LVM que respetan las exclusiones de discos, las comprobaciones de traducción, las traducciones restantes y la revisión de la documentación en todos los idiomas.
- **[@byGarcia](https://github.com/byGarcia)** — el registro de aplicaciones Docker y el seguimiento de versiones de imagen, con detectores verificados y pruebas de laboratorio, y las imágenes Docker ancladas por digest.
- **[@MattiaC46](https://github.com/MattiaC46)** — los trabajos de backup de VM y CT.
- **[@SystemIdleProcess](https://github.com/SystemIdleProcess)** — el diseño de la selección explícita del actualizador y el detector de Changedetection.io.
- **[@detlefs](https://github.com/detlefs)** — la revisión del alemán del Monitor.
- **[@pbr85](https://github.com/pbr85)** — el desvío de gzip para pigz y los helpers del registro.
- **[@phyrexia](https://github.com/phyrexia)** — el perfil de swap ZRAM y sus métricas en el Monitor.
- **[@MaEscalanteHe](https://github.com/MaEscalanteHe)** — los modelos actuales de Claude para la reescritura con IA.
- **[@fklnc94](https://github.com/fklnc94)** y **[@wolly6973](https://github.com/wolly6973)** — las notificaciones de nodos del clúster y el descarte de montajes remotos obsoletos.
- **[@pdafoto](https://github.com/pdafoto)**, **[@gabglus](https://github.com/gabglus)**, **[@dave100fuegos](https://github.com/dave100fuegos)** y **[@WRCAs](https://github.com/WRCAs)** — las aplicaciones sugeridas para el catálogo OCI y sus pruebas, y los detectores de LazyLibrarian y PeaNUT.
- **[@shtefko](https://github.com/shtefko)**, **[@Joshua1264](https://github.com/Joshua1264)**, **[@sbaghdadi](https://github.com/sbaghdadi)**, **[@ash34](https://github.com/ash34)**, **[@bartclone](https://github.com/bartclone)**, **[@spectante](https://github.com/spectante)**, **[@linux-fertxo](https://github.com/linux-fertxo)**, **[@sponger544](https://github.com/sponger544)**, **[@LucasR3C3](https://github.com/LucasR3C3)**, **[@tropicaljoe](https://github.com/tropicaljoe)**, **[@rollingafull](https://github.com/rollingafull)**, **@sahartford**, **@christiannieveslauz**, **Maragath**, **Charly Silva**, **Nicolas Ortuzar** y **Rafael Fernández Díez** — los informes detrás del tratamiento de `/etc/pve`, los errores de log persistentes, los backups del host con SELinux, el recuento y el log de actualizaciones, los repositorios Borg remotos, el reposo de los discos, la post-instalación en cualquier idioma, el nombre del nodo en hosts lentos, el passthrough de GPU en APU AMD, la restauración del certificado, las correcciones para AMD, las notificaciones de backup por HTTPS, las exclusiones de almacenamiento, los descartes permanentes, los directorios compartidos del host, los backups del host en un clúster, los backups de trabajos anteriores, el historial de notificaciones, la coherencia de las versiones de aplicaciones y las métricas históricas en hosts más lentos.

Los comentarios son bienvenidos en [Discussions](https://github.com/MacRimi/ProxMenux/discussions) o como issue.

---

Para el historial completo de cambios, consulta [Releases](https://github.com/MacRimi/ProxMenux/releases).

---


## 2026-09-02

### Nueva versión ProxMenux v1.2.6

Una versión centrada en restaurar el soporte del Asistente IA para endpoints compatibles con OpenAI alojados en IPs privadas, loopback y redes Docker, alinear el asistente de Secure Gateway con la arquitectura real del host, y consolidar varias mejoras que ya venían acumulándose en develop: entrega atómica de notificaciones, puerto SSH personalizado para destinos remotos Borg, token opcional de la API de GitHub para el seguimiento de versiones de aplicaciones y notificaciones de fallo de replicación con contexto completo.

---

## 🛠 Endpoint OpenAI personalizado del Asistente IA — URLs de LAN / Docker / localhost

- Los endpoints compatibles con OpenAI accesibles en IPs privadas, loopback o redes Docker (LiteLLM, LM Studio, LocalAI, vLLM, OmniRoute, proxies autoalojados…) se aceptan al cargar el catálogo de modelos y al validar la configuración de IA.
- El desplegable muestra el motivo devuelto por el servidor (o el error de red subyacente) justo debajo del botón *Cargar*, así una configuración incorrecta deja de aparecer como una lista vacía y silenciosa.
- Traducido a todos los idiomas del Monitor.

Reportado en la [issue #325](https://github.com/MacRimi/ProxMenux/issues/325) por [@jorgeffonte](https://github.com/jorgeffonte).

---

## 🛠 Asistente Secure Gateway — la plantilla LXC coincide con la arquitectura del host

- La descarga de la plantilla Alpine filtra los resultados de `pveam available` por la arquitectura del host (mediante `dpkg --print-architecture`, con fallback a `uname -m`), así un host Proxmox x86_64 recibe la plantilla `amd64` y un host arm64 recibe la plantilla `arm64`.
- La selección de plantilla local aplica el mismo filtro de arquitectura al reutilizar una plantilla Alpine ya descargada.
- `pct create` se invoca con `--arch <host>` explícito para que los metadatos del contenedor reflejen la arquitectura real del host.

Reportado en la [issue #324](https://github.com/MacRimi/ProxMenux/issues/324) por [@N0X4DD0](https://github.com/N0X4DD0).

---

## 🔔 Entrega atómica de notificaciones

- Los eventos de notificación reservan su huella de deduplicación de forma atómica antes del procesado por IA y del envío por canal, de modo que colectores concurrentes, callbacks de finalización o procesos Monitor paralelos accidentales no pueden enviar el mismo evento dos veces.
- La reserva se comparte a través de SQLite, expira de forma segura si una ejecución se interrumpe y se libera cuando ningún canal tiene éxito, preservando los reintentos ante fallos transitorios de transporte.

---

## 🗄 Destino remoto Borg — puerto SSH personalizado

- El diálogo *Añadir destino Borg* del Monitor y el TUI del shell (`menu` → *Host Backup* → *New Borg target*) aceptan un puerto SSH personalizado. El valor por defecto sigue siendo `22`; cualquier valor entre 1 y 65535 se incrusta en la URL `ssh://user@host:port/path` persistida.
- `BORG_RSH` respeta el puerto personalizado en el momento del backup, así los jobs programados y las ejecuciones manuales alcanzan el puerto correcto.
- El flujo de instalación automática de clave (`generate-auto`) también apunta al puerto personalizado.
- Totalmente retrocompatible con las entradas existentes en `borg-targets.txt` creadas sin puerto explícito.
- Las sondas de capacidad sobre SSH también respetan el puerto personalizado, así la insignia *Available* permanece precisa en puertos no estándar.

Reportado en la [discusión #236](https://github.com/MacRimi/ProxMenux/discussions/236) por [@songochain](https://github.com/songochain).

---

## 🎯 Seguimiento de versiones de aplicaciones — token opcional de la API de GitHub

- **Settings → GitHub API** acepta un token de acceso personal opcional para las comprobaciones de releases y tags cuando se agota la cuota anónima de GitHub.
- El token se guarda cifrado, nunca se devuelve al navegador y puede sustituirse o eliminarse de forma independiente del servicio de Notificaciones.
- El flujo anónimo de GitHub sigue siendo el predeterminado; no se requiere un token mientras la cuota compartida sin autenticar esté disponible.
- El error de límite de tasa apunta al ajuste real y está traducido en todos los idiomas del Monitor.

Reportado en la [discusión #306](https://github.com/MacRimi/ProxMenux/discussions/306) por [@SystemIdleProcess](https://github.com/SystemIdleProcess).

---

## 🔁 Notificaciones de fallo de replicación — contexto completo del job

- Los webhooks nativos de replicación de Proxmox resuelven el ID del trabajo de replicación, el ID de la VM/LXC afectada y el nombre del guest antes de renderizar la notificación.
- El bloque de error exacto proporcionado por Proxmox se conserva como motivo, incluyendo fallos multilínea, con el mensaje completo como fallback seguro cuando el bloque no está presente.
- Las notificaciones de replicación se identifican por su ID de job completo, así los fallos de trabajos de replicación distintos permanecen independientes durante la deduplicación.

Reportado por Ale R.

---

Para el historial completo de cambios, consulta [Releases](https://github.com/MacRimi/ProxMenux/releases).

---


## 2026-09-01

### Nueva versión ProxMenux v1.2.5

Esta versión convierte la gestión de aplicaciones de los contenedores LXC en una función completa del Monitor. El nuevo panel **Apps** reúne los accesos web del nodo, mientras que **Easy Updates** permite comprobar y aplicar por separado actualizaciones del sistema operativo, aplicaciones, Docker Engine e imágenes Docker. ProxMenux incorpora además un catálogo de detección con más de 380 aplicaciones, ocho idiomas en el Monitor, orden de navegación personalizable y mejoras importantes en copias del host, automatización, salud del sistema, hardware y post-instalación.

---

## 🚀 Apps — un lanzador para los servicios del nodo

- Nueva pestaña superior **Apps** con todos los enlaces web registrados en los LXC y los enlaces personalizados añadidos por el usuario.
- Búsqueda, categorías, ordenación y acceso directo al LXC o VM relacionado.
- Los enlaces personalizados permiten integrar servicios alojados en máquinas virtuales, endpoints externos, reverse proxies o cualquier URL habitual.
- Las aplicaciones Docker se muestran como servicios del motor que las aloja, evitando presentarlas como aplicaciones nativas independientes del LXC.
- Los iconos, categorías y estados se adaptan al tema y al idioma seleccionado.

---

## 🔄 Easy Updates para LXC

- La pestaña **Updates** separa claramente las actualizaciones del sistema operativo, de cada aplicación registrada, de Docker Engine y de cada proyecto o imagen Docker.
- Los métodos compatibles con **Proxmox VE Helper-Scripts**, incluidos contenedores antiguos y actuales, se detectan automáticamente cuando existe un actualizador válido.
- Las aplicaciones instaladas manualmente pueden usar detectores de versión y comandos de actualización personalizados.
- Nueva **Actualización en bloque**: el usuario decide qué aplicaciones, Docker Engine y proyectos Docker acompañan a la actualización obligatoria del sistema operativo.
- Los servicios pertenecientes a un mismo proyecto Compose se actualizan en una sola operación para evitar recreaciones repetidas.
- Las comprobaciones de imágenes Docker se basan en el digest del registro, siguen el ciclo de 24 horas y también pueden forzarse con **Comprobar ahora**.
- Los resultados se mantienen en caché y se actualizan tras guardar una aplicación, completar una actualización o producirse un evento de arranque, parada, reinicio o restauración del guest.

---

## 🎯 Catálogo de detección de aplicaciones

- Nuevo catálogo generado a partir de los scripts LXC reales de `community-scripts/ProxmoxVE`, fijando un commit concreto para que cada generación sea reproducible.
- Más de **380 aplicaciones** cubiertas mediante detectores de paquete dpkg/apk, binario, archivo con expresión regular, distribución Python y métodos Docker.
- Detectores alternativos y rutas verificadas permiten reconocer tanto instalaciones modernas como estructuras históricas.
- Nombre, web oficial, puerto predeterminado, categoría y logotipo pueden rellenarse automáticamente y siguen siendo editables.
- El botón **Buscar aplicaciones** permite lanzar una detección completa solo para el LXC seleccionado cuando se haya instalado algo nuevo.

---

## 🌍 Monitor multilingüe y navegación personalizable

- El Monitor está disponible en **inglés, español, alemán, francés, italiano, portugués, eslovaco y sueco**.
- Nueva opción **Orden de navegación** para reorganizar las pestañas principales y elegir de forma indirecta qué vista abre primero.
- La selección se conserva por dispositivo y también se respeta en el menú móvil.
- La documentación incorpora un flujo incremental y reanudable para mantener los idiomas sin sobrescribir traducciones revisadas por personas.

---

## ⚡ Monitor, automatización y experiencia de uso

- Los modales de VM/LXC y sus pestañas reutilizan datos precargados por guest, reduciendo esperas y evitando recargas completas al cambiar de vista.
- Nueva **Actions API** para reinicio/apagado del host, actualización segura de Proxmox, actualización de ProxMenux y operaciones de VM/LXC desde Home Assistant, Ansible u otras automatizaciones.
- **Pushover** se incorpora como canal nativo de notificaciones, con credenciales cifradas, prioridad para alertas críticas y los mismos filtros que el resto de canales.
- Fail2Ban permite gestionar desde Seguridad las redes e IP de confianza.
- Network Flow reconoce interfaces bond y respeta la preferencia Bits/Bytes.

---

## 🩺 Salud, almacenamiento y hardware

- Las alertas de memoria combinan uso alto de swap con RAM realmente disponible, reduciendo falsos positivos en hosts Proxmox con ZFS.
- El Monitor correlaciona los sensores NVMe y `drivetemp` con el dispositivo, modelo y número de serie físicos.
- Las VM con QEMU Guest Agent muestran el uso agregado real de sus sistemas de archivos y reciben alertas de espacio bajo.
- El instalador NVIDIA selecciona la rama mediante kernel, GPU y PCI ID, y el passthrough multi-GPU trabaja por BDF exacto para permitir que una GPU permanezca en el host mientras otra pertenece a una VM.
- La disponibilidad de storages Proxmox se decide por su estado real, aunque un backend como iSCSI no informe capacidad.

---

## 🗄 Copias y restauración del host

- Las copias conservan la configuración completa de los jobs de ProxMenux y reconstruyen de forma validada sus timers o hooks tras restaurar.
- Las rutas personalizadas se copian exactamente como las seleccionó el usuario, sin aplicar exclusiones genéricas pensadas para el perfil integrado.
- El staging aborta ante fallos reales de copia para no presentar como válido un archivo incompleto.
- La base `config.db` de pmxcfs se captura mediante una copia SQLite consistente y los pools ZFS de datos pueden importarse automáticamente durante la restauración.

---

## 🛡 Post-instalación y compatibilidad

- Funciones de post-instalación con rollback más preciso y preparación para Debian 13.
- Optimización ZFS ARC alineada con la política de Proxmox, reconciliación segura de límites duplicados y diagnósticos OOM basados en el bloque completo del kernel.
- Personalización Bashrc con elección entre directorio actual y ruta completa.
- Nombres persistentes de NIC, ajuste de bridges del firewall, Log2RAM en hosts con PBS y recompilación DKMS tras instalar un kernel nuevo reforzados para actualizaciones y re-ejecuciones seguras.

---

## 🩹 Correcciones destacadas

- Las copias de VM/LXC de larga duración ya no quedan limitadas por una espera HTTP de 60 segundos.
- Los webhooks PVE remotos conservan correctamente el secreto y los informes largos de `vzdump` llegan completos al analizador.
- El Monitor respeta discos en standby y las pruebas SMART programadas aceptan correctamente rutas `/dev/...`.
- Los jobs PBS programados conservan el fingerprint del servidor y el runner interpreta de forma segura los archivos `.env` heredados.
- Las actualizaciones seguras comprueban conectividad HTTPS en lugar de depender de ICMP.
- El certificado Proxmox/ACME utilizado por HTTPS se renueva en nuevas conexiones TLS; si el par todavía se está escribiendo o no coincide, el Monitor conserva el último contexto validado.
- La configuración de autenticación puede abrirse de nuevo después de haberla rechazado inicialmente.
- Se corrigieron instalaciones, desinstalaciones y actualizaciones de varias optimizaciones heredadas sin alterar configuraciones administradas por el usuario.

---

## 🙏 Agradecimientos

Un agradecimiento especial a **@vaso73**, cuya colaboración sostenida ha dado forma a este release: la base de i18n que hizo posible el Monitor multilingüe, la traducción completa al eslovaco y una serie de PRs de refuerzo en autenticación, Fail2Ban, flujos LXC y webhooks `vzdump` durante todo el ciclo beta 1.2.4.

Gracias también a **@agarmoli, @SystemIdleProcess, @TCBWZA, @DeXon18, @mrkaffeine92, @Turtletrumpet, @Skynet011, @mon5termatt, @gail7-github, @f3rs3n, @bofrot0603, @MrCaringi, @nikp79, @ThisWasNotTaken, @yeager, @mfmen, @Marceenek, @beyercenter, @peterurbanec, @tropicaljoe, @Dark-Witcher, @benginx, @Atredis76 y LeidenSpain** por las ideas, pruebas, traducciones, diagnósticos, parches e informes durante las betas 1.2.4.1 y 1.2.4.2.

> 📖 **Para ver todos los cambios y su narrativa completa, consulta los releases:** [Releases de ProxMenux en GitHub](https://github.com/MacRimi/ProxMenux/releases)

---



## 2026-07-22

### Nueva versión ProxMenux v1.2.4

Esta versión suma dos mejoras visibles en el propio dashboard — un botón para lanzar la actualización de Proxmox desde el Monitor de Salud, y un prompt para invitar a los usuarios móviles a instalar el Monitor como PWA — extiende el flujo de restauración de Backups con snapshots consistentes de pmxcfs (`config.db`) e importación automática de pools ZFS de datos, refina el comportamiento de Log2RAM en hosts que corren Proxmox Backup Server como servicio, refuerza el ajuste de sysctl de los bridges del firewall en todo el ciclo de vida de VMs, ajusta la optimización de ZFS ARC a su propio ámbito, hace idempotentes los nombres persistentes de NIC en re-ejecuciones, recompila automáticamente los drivers DKMS cuando entra un kernel nuevo, mantiene intacta la sesión de la terminal del Monitor cuando hay update de ProxMenux disponible, y afina cinco plantillas de notificaciones y tres chequeos del panel de salud.

---

## 🩺 Botón Update Now en el Monitor de Salud

- Nuevo botón **Update Now** dentro del modal del Monitor de Salud, en la sección **System Updates**.
- Ejecuta el flujo estándar de actualización de Proxmox (`apt update` + `dist-upgrade` + limpieza posterior) en una terminal dentro del dashboard — sin necesidad de abrir una shell.
- Solo aparece cuando hay actualizaciones pendientes; si el sistema está al día, el botón queda oculto.
- Al cerrar, el Monitor de Salud fuerza un refresh con invalidación de caché (`/api/health/full?refresh=1`) para que el contador de actualizaciones pendientes y la fila del kernel reflejen el estado post-actualización al instante, en lugar del valor pre-actualización que la caché de fondo había guardado justo antes de la ejecución.
- El script subyacente distingue el contexto: si se ejecuta sobre un host ya en producción, respeta los repositorios personalizados del usuario (no desactiva enterprise/ceph, no borra sources legacy, no purga NTP alternativos ni fuerza instalar zfsutils/chrony); si detecta un servidor virgen crea los repos base necesarios. Detecta también si hay un kernel nuevo instalado distinto del que está corriendo y pide el reboot al terminar.
- Durante la actualización se suprimen las notificaciones de `service_fail` de servicios PVE (pve-cluster, pveproxy, corosync…) porque su reinicio es parte normal del upgrade; volvían a notificarse hasta 60 s después de que apt termine.

---

## 📱 Prompt de instalación en la app para móvil

- Los visitantes por primera vez en **Android** (Chrome / Brave) e **iOS Safari** ven ahora una bottom-sheet con instrucciones claras para añadir el Monitor a su pantalla de inicio como PWA.
- La instalación se hace a través de la propia entrada del menú del navegador ("Añadir a pantalla de inicio"), que produce una PWA real instalada que se lanza en modo standalone. La bottom-sheet no intercepta el evento `beforeinstallprompt` del navegador — interceptarlo sin llegar a llamar a `prompt()` degrada la ruta manual del menú a un acceso directo simple, que es lo que apareció en las pruebas de campo.
- Dos niveles de descarte: **Not now** (temporal, reaparece a los 30 días) y **Don't show again** (permanente, almacenado en `localStorage`).
- No se muestra en escritorio, ni cuando el Monitor ya se está ejecutando como aplicación instalada.

---

## 🔔 Contenido de notificaciones — cinco refinamientos de renderizado

- **Destino de backup en título y cuerpo.** Los correos y mensajes de Telegram de backup de VM/CT llevan el storage / destino PBS, de modo que en instalaciones con varios destinos se identifica de un vistazo qué backup produjo el evento.
- **Los cuerpos de migración llevan el nodo destino real** — extraído del log de la tarea PVE para eventos `qmigrate` / `vzmigrate`.
- **Los cuerpos de snapshot llevan el nombre real del snapshot** — extraído del log de la tarea PVE para eventos `qmsnapshot` / `vzsnapshot`.
- **Las notificaciones genéricas `system_problem` incluyen la razón real** — el cuerpo del payload de PVE se surface como cuerpo de la notificación.
- **Los correos de actualización de driver NVIDIA / Coral renderizan correctamente la fila *New Version*** — el placeholder del template está ahora alineado con el campo que lee el renderer.

---

## 🩹 Panel de salud — tres chequeos reforzados

- **Dismiss silencia ahora las alertas de storage.** El flujo de acknowledge cubre `storage_unavailable`, `mount_stale`, `mount_readonly`, `lxc_disk_low`, `lxc_mount_low`, `pve_storage_full` y `zfs_pool_full` bajo la categoría `storage`, y el caché de storage se invalida al pulsar Dismiss para que el panel se refresque inmediatamente.
- **El chequeo de VMs & Containers tolera errores persistidos con la columna `details` a NULL** (#255). `_check_vms_cts_with_persistence` coalesciona un `details` ausente a un dict vacío antes de leer claves anidadas, de modo que una fila sparse suelta ya no deja el chequeo completo fuera de servicio.
- **La notificación `system_startup` se dispara una sola vez por boot.** `_check_startup_aggregation` marca la agregación como completada justo después de encolar el evento, así que el resumen de arranque llega una única vez independientemente de cuántos ticks de polling entren en la sesión.

---

## 🛠 Móvil y webhook

- **El polling del dashboard en móvil se mantiene vivo sobre HTTPS + reverse proxy.** `pwa-register.tsx` auto-desregistra cualquier Service Worker al cargar, así que la limitación en segundo plano de los navegadores móviles deja de interferir con los fetch de polling, y la instalabilidad PWA se gestiona ahora desde el nuevo prompt in-app descrito arriba.
- **La autenticación del webhook confía en todas las IPs locales del host.** El webhook interno (`/api/notifications/webhook`) acepta peticiones desde cualquier IP de una interfaz que el host posee (Tailscale, WireGuard, LAN, IPv6, más la forma IPv4 mapeada en IPv6 `::ffff:x.x.x.x` que Flask reporta en bindings dual-stack), de modo que los botones Test de PVE funcionan a través de cualquiera de ellas.

---

## 🛡 Flujo de actualización — Monitor-terminal-aware para el update y para el cambio de canal

- **La terminal WebSocket del Monitor expone ahora `PROXMENUX_TERMINAL=monitor`** en el entorno de cada shell que abre, y cada proceso hijo lo hereda. Esto le da a `menu` (y a cualquier otro flow que le importe) una vía fiable y determinista para saber que la sesión actual vive dentro del proceso del Monitor — una sesión que quedaría cortada a mitad de instalación si el servicio del Monitor se reiniciara.
- **Prompt de update de `menu`** — cuando hay una nueva versión de ProxMenux disponible y la sesión corre dentro de la terminal del Monitor, el clásico prompt yes/no se sustituye por un msgbox informativo. El msgbox nombra la nueva versión y muestra el comando canónico de una línea (`bash -c "$(wget -qLO - …)"`) para ejecutar el update desde SSH o la consola del host Proxmox. Como el flow ya ha decidido que el path in-terminal es inseguro, hay un solo botón OK — no hay yes/no que pudiera disparar el update destructivo por accidente.
- **Ajustes → Canal de release** — el mismo guard se aplica en `apply_release_channel()` de `config_menu.sh`. Seleccionar Stable ↔ Beta desde la terminal del Monitor muestra un msgbox informativo con el comando `wget` exacto para el canal destino (usando la misma URL que el flow habría descargado por su cuenta) y vuelve al menú en lugar de ejecutar el installer en el sitio.
- **Tras pulsar OK, ambos flows continúan con normalidad.** El usuario sigue usando ProxMenux desde la misma terminal sin restricciones; solo el paso destructivo queda enrutado a otro sitio. No hay bloqueo ni acción forzada.
- **Las sesiones SSH, la consola del host Proxmox y cualquier entorno donde `PROXMENUX_TERMINAL` no sea `monitor` mantienen el comportamiento anterior** y pueden actualizar o cambiar de canal como siempre. El cambio solo afecta al caso en el que hacerlo en el sitio rompería la sesión activa.
- **Nota de bootstrap**: como `PROXMENUX_TERMINAL=monitor` lo añade el AppImage que ship-ea esta release, el guard solo empieza a proteger sesiones una vez que el host está en 1.2.4 o posterior. La primera actualización a 1.2.4, si se dispara desde la terminal del Monitor, aún puede caer en el comportamiento antiguo — a partir de 1.2.4 el guard queda en su sitio.

---

## 🔧 Flujo de actualización — Drivers DKMS recompilados cuando entra un kernel nuevo

- **Cuando `apt full-upgrade` deja preparado un kernel más nuevo que el que está en marcha, `update-pve-safe.sh` recompila ahora los drivers DKMS instalados por ProxMenux contra ese nuevo kernel.** El botón Update Now del Monitor de Salud y la utilidad CLI `utilities/proxmox_update.sh` delegan ambos en `update-pve-safe.sh`, así que las dos vías ganan el comportamiento. El paso lee `components_status.json`, cruza los componentes DKMS que ProxMenux gestiona (`nvidia_driver`, `coral_driver`), instala las cabeceras de kernel correspondientes (`proxmox-headers-<newkver>` o `pve-headers-<newkver>`) si no están ya presentes, y ejecuta `dkms autoinstall -k <newkver>`. Después verifica vía `dkms status` que cada módulo esperado (`gasket` para Coral, `nvidia` para el driver NVIDIA) haya alcanzado el estado `installed` para el nuevo kernel — si alguno no lo hizo, cae al camino `--auto-reinstall` de cada instalador.
- **Un whiptail msgbox anuncia la recompilación antes de ejecutarla.** Un solo botón OK — no hay yes/no. Nombra el kernel entrante y lista los componentes DKMS que se van a recompilar, de modo que el usuario ve exactamente qué está a punto de suceder. Dado que dejar los drivers DKMS sin recompilar dejaría el sistema con un kernel funcional pero TPU / GPU no operativos al arrancar, se trata de transparencia, no de decisión — al pulsar OK se reconoce el trabajo posterior y el flujo procede. Las invocaciones no interactivas (cron, batch sin terminal, sin whiptail) omiten el msgbox y registran la misma información.
- **Solo se consideran componentes registrados como `installed` en `components_status.json`.** Un host sin drivers DKMS gestionados por ProxMenux no ve msgbox ni paso de recompilación. Los hosts que nunca ejecutaron el instalador de Coral o NVIDIA no se ven afectados.
- **Si la recompilación falla, no se aborta la actualización.** Si un módulo DKMS no puede recompilarse contra el nuevo kernel (ruptura de API upstream, dependencia faltante), el flujo de actualización termina normalmente, se nombran los componentes concretos que fallaron en el resumen, y el usuario puede re-ejecutar su instalador a mano tras el reboot. El paso es best-effort por diseño — un desajuste kernel/driver es un problema upstream, no algo que el flujo de actualización deba tratar como fallo.
- El helper compartido `pmx_rebuild_dkms_after_kernel` vive en `scripts/global/utils-install-functions.sh`, de modo que futuros actualizadores o utilidades CLI pueden reutilizarlo con una única llamada.

---

## 🔌 Post-install — Nombres persistentes de NIC ahora idempotentes

- **Los ficheros `.link` gestionados por ProxMenux llevan ahora un prefijo distintivo y un marcador interno.** Se escriben como `10-proxmenux-<iface>.link` y la primera línea de cada fichero es `# Managed by ProxMenux — do not edit`. Ambos se comprueban en los pasos de reconciliación y desinstalación antes de tocar un fichero, de modo que cualquier cosa que el usuario haya escrito a mano o que venga de otro paquete queda a salvo.
- **Cada re-ejecución de `setup_persistent_network` reconcilia las entradas de ProxMenux.** En cada invocación se recorren los ficheros `10-proxmenux-*.link` existentes, se extrae el valor `MACAddress=`, se compara con las MAC actualmente presentes en `/sys/class/net/`, y se eliminan únicamente las entradas propiedad de ProxMenux cuya MAC ya no está. Reemplazos de tarjetas, cambios de NIC y migraciones de hardware dejan de acumular mapeos huérfanos en cada re-ejecución.
- **Los ficheros con formato 1.0 (`10-<iface>.link`, escritos por la versión anterior) se migran automáticamente en la primera ejecución de la nueva función.** Si el fichero coincide con la plantilla exacta que usaba el código 1.0 (dos secciones, `MACAddress=` + `Name=`, nada más), se elimina y se reemplaza por el `10-proxmenux-<iface>.link` en un solo paso. Cualquier fichero que no coincida con esa plantilla exacta se deja intacto.
- **El desinstalador (`uninstall_persistent_network`) elimina ahora solamente ficheros que cumplan a la vez el prefijo `10-proxmenux-` y el marcador en la primera línea.** El anterior barrido `rm -f /etc/systemd/network/*.link` desaparece — los `.link` escritos por el usuario permanecen en su sitio con independencia de su nombre.
- **Implementación única compartida.** Las tres copias de `setup_persistent_network` (`auto_post_install.sh`, `customizable_post_install.sh`, `network_menu.sh`) y el desinstalador delegan ahora en `pmx_setup_persistent_network` / `pmx_uninstall_persistent_network` en `scripts/global/utils-install-functions.sh`. Los futuros arreglos no pueden dejar una copia atrás.
- Se sube `FUNC_VERSION` de 1.0 → 1.1 en las tres llamadas, de modo que el detector de actualizaciones de ProxMenux vuelve a ejecutar la función en hosts que ya tenían la 1.0. Esa primera re-ejecución hace la migración legacy y la reconciliación en un solo paso.

---

## 🧮 Post-install — Optimización de ZFS ARC ajustada a su ámbito

- **`optimize_zfs_arc` establece ahora únicamente `zfs_arc_max`.** La función escribe una sola línea en `/etc/modprobe.d/99-zfsarc.conf`: `options zfs zfs_arc_max=<cap>`. `zfs_arc_min` queda en el valor por defecto de OpenZFS (auto-calculado como el mayor entre 32 MiB y ~1/32 de la RAM), y los tunables de L2ARC (`l2arc_noprefetch`, `l2arc_write_max`) y de TXG (`zfs_txg_timeout`) — que quedan fuera del ámbito de una optimización del ARC — se dejan en los valores por defecto de OpenZFS salvo que el usuario los configure explícitamente.
- **Se regenera ahora el initramfs tras escribir el fichero.** En sistemas con ZFS-on-root el módulo ZFS se carga desde el initramfs antes de que el sistema en marcha lea `/etc/modprobe.d/`, así que un simple reboot no bastaba para que el nuevo cap surtiera efecto. `update-initramfs -u -k all` se ejecuta justo después de escribir el fichero, más `proxmox-boot-tool refresh` en hosts con systemd-boot, de modo que el valor se aplica en el siguiente arranque en lugar de quedar sombreado por la copia obsoleta del initramfs.
- **La función se protege con la presencia de un pool ZFS vivo** (chequeo `zpool list`), de manera que se convierte en no-op en hosts que no usan ZFS.
- **Los valores del cap usan tamaños binarios limpios**: 512 MiB hasta 16 GB de RAM, 1 GiB hasta 32 GB, RAM/8 por encima — con un suelo de 512 MiB para que una lectura defectuosa de memoria no deje un ARC inutilizablemente pequeño.
- Se sube `FUNC_VERSION` de 1.0 → 1.1, de modo que el detector de actualizaciones de ProxMenux vuelve a ejecutar la función en hosts que ya tenían la 1.0. Como la escritura es una reescritura completa de `99-zfsarc.conf`, ejecutar la función actualizada una vez reemplaza el fichero entero limpiamente. El desinstalador ejecuta ahora también `update-initramfs` + `proxmox-boot-tool refresh` tras restaurar o eliminar la configuración, de modo que la reversión se propaga al initramfs de la misma manera.

---

## 🔥 Post-install — Ajuste de sysctl en los bridges del firewall reforzado

- **El ajuste de `rp_filter=0` y `log_martians=0` sobre las interfaces del firewall bridge (`fwbr*`, `fwln*`, `fwpr*`, `tap*`) se aplica ahora también a las interfaces que Proxmox crea al arrancar, parar, reiniciar o migrar una VM.** Se añade `/etc/udev/rules.d/99-proxmenux-fwbr-tune.rules`, que dispara un helper por cada evento `net`/`add` matcheando esos prefijos, de modo que cada interfaz nueva obtiene el valor correcto inmediatamente sin necesidad de reboot ni de reejecutar el post-install.
- **La lógica de ajuste se ha reorganizado en un helper independiente** en `/usr/local/sbin/proxmenux-fwbr-tune`, compartido por el barrido inicial (servicio `proxmenux-fwbr-tune.service`, tipo oneshot) y por la regla udev. Al instalar se hace además un barrido explícito para que la sesión actual vea el cambio sin esperar al siguiente ciclo de VM.
- **El flujo configurable (`customizable_post_install.sh`) incorpora ahora el mismo helper + servicio + regla udev + barrido inicial que el flujo automático**, para que ambos variantes de post-install dejen el sistema en el mismo estado.
- Ambas funciones `apply_network_optimizations` suben `FUNC_VERSION` de 1.0 → 1.1, de modo que el detector de actualizaciones de ProxMenux vuelve a ejecutar la función en hosts que ya tenían la 1.0. El desinstalador (`uninstall_network_optimization`) se amplía para borrar el nuevo helper y la regla udev, y recargar udev.

---

## 🧰 Post-install — Log2RAM + PBS

- **Rotación automática de los logs de la API de PBS cuando `proxmox-backup-server` corre como servicio en el host.** Ambos instaladores de Log2RAM (`install_log2ram_auto` y el configurable `configure_log2ram`) detectan PBS mediante `dpkg-query` y dejan `/etc/logrotate.d/proxmox-backup-api` con una regla de rotación por tamaño (20MB × 3 copias) más `/etc/cron.hourly/proxmox-backup-logrotate`. En un host PVE que además ejecuta PBS como servicio, `pvestatd` sondea el datastore local cada pocos segundos y cada sondeo escribe en `/var/log/proxmox-backup/api/access.log` y `auth.log` — el paquete upstream de PBS no incluye regla de logrotate para esos ficheros, y esta regla los mantiene acotados de modo que un `/var/log` respaldado por tmpfs permanece cómodamente dentro del presupuesto. En hosts sin PBS como servicio no se crea nada.
- **Script upstream `log2ram` parcheado a `rsync -aXv --no-acls` justo después de `install.sh`.** Ambos instaladores reescriben la llamada en el sitio con un `sed` guardado por `grep -q` (deja backup en `.proxmenux.bak`, no-op si una futura release upstream ya no incluye `-A`). Los atributos extendidos (`-X`) se preservan. Resultado: `log2ram write` finaliza limpio en sistemas de ficheros de `/var/log.hdd` que no aceptan ACLs POSIX (ZFS con `acltype=off`, ext4 montado sin la opción `acl`) — sin mensajes de `set_acl: Operation not supported` / salida 23.
- **El bloque de emergencia de `log2ram-check.sh` rota los logs de PBS antes de truncar.** Cuando `/var/log` cruza el umbral del 92%, el script de auto-sync ejecuta ahora `logrotate -f /etc/logrotate.d/proxmox-backup-api` (solo si el fichero de regla existe) *antes* de truncar `pveproxy/access.log`, `pveproxy/error.log` y `pveam.log`. El historial reciente de accesos/autenticación de PBS se conserva en los `.gz` rotados en lugar de perderse. Se subió `FUNC_VERSION` de 1.2 → 1.3 en `install_log2ram_auto` y `configure_log2ram`, y el comentario de cabecera del `log2ram-check.sh` embebido de v1.2 → v1.3.

## 🗄 Restauración de backup — snapshot de pmxcfs + pools ZFS de datos

- **`/var/lib/pve-cluster/config.db` se captura ahora con `sqlite3 .backup`.** pmxcfs (`/etc/pve`) es servido por `pve-cluster` desde ese almacén SQLite, así que un rsync directo del fichero raw con el servicio en marcha puede pillarlo a mitad de checkpoint WAL y aterrizar en el archivo como una copia inconsistente. `hb_prepare_staging` ejecuta ahora `sqlite3 /var/lib/pve-cluster/config.db ".backup '$staging/…/config.db'"` antes del rsync general — la vía canónica (documentada por Proxmox) para snapshotear el almacén de forma consistente mientras `pve-cluster` sigue sirviendo tráfico, con downtime cero para el cluster. El rsync general de `/var/lib/pve-cluster` excluye ahora `config.db`, `config.db-wal` y `config.db-shm` para que nada sobrescriba el dump consistente. Los hosts sin `sqlite3` recurren a una copia raw llamada `config.db.raw-fallback`, que el helper de recuperación promociona a `config.db` antes de arrancar `pve-cluster`. Los metadatos registran qué vía se usó vía `pmxcfs_config_db=sqlite_backup|raw_fallback` en `metadata/run_info.env` para trazabilidad. La ruta de restauración sigue usando el patrón canónico `systemctl stop pve-cluster → cp → systemctl start pve-cluster` (`apply_pending_restore.sh` y el helper de recuperación standalone que se escribe junto a cada directorio de cluster extraído), así que la DB que el usuario trae de vuelta es ahora consistente garantizada en lugar de una copia raw de estado en vuelo.

- **Los pools ZFS de datos listados en el backup ahora se importan automáticamente durante la restauración.** El nuevo paso `_rs_import_data_pools` corre tras el apply de configs, recorre `storage_inventory.zfs_pools[]`, excluye el pool raíz (ya montado por el sistema) y lanza `zpool import <nombre>` para cada pool no-raíz cuyos discos estén todos presentes en este host. Cuando ZFS rechaza el import por *foreign* — el caso típico tras una instalación fresh que regraba la etiqueta on-disk con un `hostid` nuevo — el paso reintenta con `-f` y reporta el pool como forzado para dejar trazabilidad. Los pools a los que les falta algún disco se omiten con un aviso claro en lugar de importarse en modo degradado. Todo esto cierra el caso habitual en el que `zfs-import-scan.service` fallaba al boot tras una instalación fresh y dejaba el pool de datos separado indisponible hasta ejecutar `zpool import -f` a mano.
- **El resultado del auto-import persiste en la tarjeta post-restauración.** El paso escribe una sección `data_pools_import` en `/var/lib/proxmenux/restore-state.json` (el mismo JSON que la tarjeta de la pestaña Backups consulta) y un log crudo en `/var/log/proxmenux/restore-datapools-<timestamp>.log`. La tarjeta muestra dentro de Detalles un bloque dedicado con cinco filas coloreadas (Importados / Forzados / Omitidos parcial / Omitidos ausentes / Fallidos), así que el resumen queda consultable después de cerrar el terminal de restauración, y la entrada se preserva en el historial del run para consulta posterior.
- **Pools ZFS creados con `by-partuuid` o `/dev/sdX` en bruto reconocidos por el chequeo de presencia de discos.** El paso de auto-import y `validate_storage.sh` tratan como absolutas las entradas de `devices_by_id` que empiezan por `/` y solo prependen `/dev/disk/by-id/` a los basenames desnudos, de modo que los pools construidos contra partition UUIDs o dispositivos de bloque en bruto se detectan como presentes cuando sus discos están en el host.
- **`/etc/systemd/network` añadido a las rutas de backup por defecto.** Ese directorio contiene los ficheros `.link` de systemd que fijan los nombres de las NICs a su MAC a través de actualizaciones de kernel y reinstalaciones — el `setup_persistent_network` del post_install los escribe para cada interfaz física, y los usuarios pueden dejar los suyos también para renombrar una NIC a algo significativo. Preservarlos a través de una restauración sobre instalación fresh mantiene intacta en el destino la política de nombres de NIC del host origen, de modo que las entradas de `/etc/network/interfaces` que referencian nombres custom siguen resolviendo tras la restauración.

---

## 🙏 Agradecimientos

- **@pepenai** — dashboard en móvil sobre HTTPS + reverse proxy.
- **Pepo** — autenticación de webhook desde FQDN Tailscale.
- **@ash34** (#255) — chequeo VM/CT con la columna `details` a NULL.
- **@f3rs3n** (#256, #257, #258) — ajuste de sysctl en bridges del firewall, ámbito de la optimización de ZFS ARC y reconciliación de nombres persistentes de NIC.
- **Juan C.** — auto-import de pools ZFS de datos tras instalación fresh.
- **David Barbero (@sikete)** — recompilación de drivers DKMS al actualizar el kernel.


## 2026-07-14

### Nueva versión ProxMenux v1.2.3


![ProxMenux Backups](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_backup.png)

Consolidación estable del **ciclo beta v1.2.2.x** (v1.2.2.1 → v1.2.2.2 → v1.2.2.3). La novedad principal es una nueva sección **Backups** con un flujo para crear / programar / restaurar contra Local, PBS y Borg, una tarjeta de progreso en tiempo real de post-restore, un diálogo de cifrado PBS, y una restauración *direction-aware* que gestiona los saltos entre kernels. Alrededor de eso: una nueva vista de topología Network Flow, tarjetas rediseñadas en Overview / VM & LXC / Storage / Network, notificaciones con informcacion más ricas  sin necesidad de IA, un panel Health Monitor Thresholds actualizado, y una re-verificación completa del catálogo de modelos IA en los cinco providers soportados.

---

## 🗄️ Backups integrados en el Monitor

- **Crear / programar / restaurar** copias del host contra destinos **Local**, **Proxmox Backup Server** y **Borg** desde el dashboard.
- **Dos modos de programación**: timer systemd propio, o *attached* a un job vzdump PVE existente (recomendado) con retención heredada de la tarea de copia en cada ejecución.
- **Cifrado PBS con blob de recuperación**: los backups cifrados almacenan una copia de la keyfile envuelta con passphrase como grupo `-keyrecovery` junto a cada backup, para que una instalación instalacion nueva de proxmox siempre pueda recuperar la clave con la passphrase del usuario.
- **Restauración direction-aware**: reaplica ajustes IOMMU / VFIO / GRUB en saltos entre kernels, protege paquetes críticos del cascade-remove, re-mapea NICs automáticamente tras un cambio de placa base.
- **Tarjeta de progreso post-restore en vivo**: tras el reboot, la pestaña Backups muestra una tarjeta en tiempo real con hitos paso a paso, estado por componente (NVIDIA, Intel GPU tools, Coral, AMD tools) y un log tail con filtro "Issues only". Las restauraciones pasadas quedan archivadas y navegables.
- **Gestión de la keyfile PBS inline en el Monitor**: cada fila de destino PBS expone Descargar / Subir / Eliminar para la keyfile, más un toggle Sí/No + passphrase + botón Apply contextual para el escrow. Cuando la keyfile instalada no coincide con el manifest del backup, View contents / Download / Restore ahora muestran un panel ámbar estructurado con el fingerprint requerido, para saber qué keyfile importar.

---

## 🌐 Diagrama Network Flow

- Nueva vista de topología en vivo en la pestaña **Network**: NICs → host → bridges → LXCs / VMs.
- Pulsos rx / tx animados en cada enlace interno — respuesta inmediata a *"¿qué guest está tirando o empujando ahora mismo?"* sin cruzar varios paneles.
- Layout en árbol diseñado para leerse limpio en dispositivos móviles.

---

## 🎨 Tarjetas rediseñadas en Overview / VM & LXC / Storage / Network

- Layouts rediseñados para lectura más rápida y con información más densa y práctica.
- Números clave a la vista de un vistazo, agrupados por relevancia.
- Grid responsive que se comporta limpio desde móvil hasta ultrawide.
- Las tarjetas de **Physical Disks** y **Physical Interfaces** en Storage y Network son el cambio visual más grande — presentación por-item más clara.

---

## 🔔 Notificaciones más ricas out of the box

Para quienes **no** usan un agente de enriquecimiento con IA, el cuerpo de las plantilas ahora añade contenido más útil:

- Los títulos nombran el objeto afectado (`Storage 'PBS' unavailable` en vez de `1 Proxmox storage(s) unavailable`, `Network connectivity lost — vmbr0`, `3 health checks degraded — Storage (myPBS), Network (vmbr0), CPU`).
- Las listas largas muestran los top offenders con una coleta `…and N more` para no perder nada en silencio.
- Las notificaciones de recovery preservan la misma identidad usada en la alerta.
- Los usuarios con enrichment IA siguen recibiendo su reescritura personalizada encima de esta base mejorada.

---

## 🩺 Panel Health Monitor Thresholds rediseñado

- El panel **Settings → Health Monitor Thresholds** que controla los niveles Warning y Critical por categoría (CPU, memoria, temperatura, storage, disks, …) se ha rediseñado con agrupación visual más clara e hints inline.
- Ajustar un threshold ahora es un par de clicks en vez de scrollear por un muro de números.

---

## 🛠 Fixes destacados

- **SMART en enclosures USB-NVMe / USB-SATA que reportan `removable=0`** — los enclosures que reportan `removable=0` (ASMedia, JMicron, Realtek, ASM105x) ahora hacen walk de sysfs para detectar attachment USB, así se prueba el pass-through `-d snt*` y aparecen el modelo real del drive, serial, temperatura, power-on hours y health. El sampler del histórico de temperatura hereda el mismo fix.
- **Prompt de cifrado PBS reworked** a una única pregunta explícita *Encrypt this backup?* Sí/No — nada se sube a PBS a menos que la respuesta sea Sí. Solo cuando no hay keyfile instalada aparece un segundo diálogo que pregunta si generar una nueva o importar una existente. Cancelar nunca deja una keyfile fantasma detrás.
- **Los backups attached programados ahora heredan retención en cada ejecución** — los jobs attached a un padre vzdump PVE releen la config `prune-backups` del padre en cada run y reescriben `KEEP_*` según corresponda. Antes quedaba congelado al valor del momento de creación del job.
- **El installer ya no auto-relanza `menu` tras un update** — el `exec MENU_SCRIPT` al final del update path disparaba errores visibles *"line: syntax"* cuando bash intentaba leer el `/usr/local/bin/menu` recién reescrito por debajo. El flujo ahora sale limpio; el usuario teclea `menu` cuando esté listo. `change_release_channel` en Settings no se ve afectado.
- **PBS restore listing roto en Proxmox 9 / jq 1.7** — `hb_pbs_list_snapshots` cambió de la forma prefix `and not (...)` (jq 1.7 la rechaza) a la postfix `and ((...) | not)` (ambos jq 1.6 y 1.7 la aceptan). También se quitó un `2>/dev/null` que enmascaraba el error de parseo.
- **`run_scheduled_backup.sh` ya no crashea cuando `LANGUAGE` está unset** — las invocaciones cron / systemd ahora cargan el idioma + inicializan el cache de traducción antes de hacer source a las funciones que lo requieren.
- **Los prompts de restore de archive local ya no se congelan en silencio** — `hb_prompt_restore_source_dir` y `hb_prompt_local_archive` usan el TTY handoff fd-9 ya aplicado en otros sitios.
- **El modal de terminal auto-focusea xterm** para que `dialog --yesno` dentro de scripts CLI reciba las flechas en lugar del botón Close.
- **NVIDIA VFIO passthrough escribe `vfio_passthrough` de vuelta en `components_status.json`** — `switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh` y `add_gpu_vm.sh` actualizan el status del componente al cambiar el estado del driver. El auto-reinstall post-restore ya no pisa NVIDIA en hosts dejados intencionadamente en modo VFIO.
- **Las notificaciones de update de Secure Gateway ya no arrastran un `— v` colgando** — cuando solo hay paquetes sidecar que actualizar (Tailscale mismo sin cambio), el título dice `secure-gateway update available — v<current> (packages only)` y el body muestra una única línea "Tailscale: v… (unchanged — only sidecar packages need updating)" en vez de la confusa flecha `v → v`.
- **Auto-migración de modelos IA deprecados** — usuarios con `claude-3-5-haiku-latest`, `claude-3-5-sonnet-latest` o `claude-3-opus-latest` (todos 404 upstream ahora) se migran en silencio a la recomendación actual (`claude-haiku-4-5`, etc.) dentro de las 24 h del upgrade, con una notificación `ai_model_migrated` explicando qué pasó.
- **NVIDIA installer ya no bloqueado a la branch recomendada** (#248) — `filter_option_c_branch` requería un match EXACTO de major branch contra la recomendada por kernel, así que los usuarios de kernel 7.0.14 solo veían drivers 580.x aunque builds concretos de 580.x fallaran al compilar contra el toolchain nuevo de PVE 9.1. El filtro ahora acepta branch ≥ recomendada, así que branches estables más nuevas (590 / 595 / 600) son seleccionables in-menu cuando compilan. `MIN_DRIVER_VERSION` sigue vigilando el suelo.
- **Minor variado** — la URL del webhook PVE sigue el estado SSL activo; las disk observations se registran antes del gate SMART; la pantalla de Login ya no se traga un 401 para siempre tras un stale-token breve; los toggles visibles en tema claro.

---

## 🤖 Refresh de providers IA

`AppImage/config/verified_ai_models.json` refrescado con verificación funcional contra los cinco providers soportados (`_updated: 2026-07-14`):

| Provider    | Eliminados (deprecados / 404)                                                                 | Añadidos / mantenidos                                                                                              | Recomendado                       |
|-------------|-----------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------|-----------------------------------|
| groq        | `llama-3.1-70b-versatile`, `llama3-70b/8b-8192`, `mixtral-8x7b`, `gemma2-9b-it`                | `llama-3.3-70b-versatile`, `llama-3.1-8b-instant`, `llama-4-scout`, `openai/gpt-oss-20b`, `openai/gpt-oss-120b`    | `llama-3.3-70b-versatile`         |
| gemini      | `gemini-2.0-flash*`, `gemini-1.5-flash`, `gemini-1.0-pro`                                     | `gemini-flash-lite-latest`, `gemini-2.5-flash-lite/flash`, `gemini-3-flash-preview`, `gemini-3.1/3.5-flash-lite/flash` | `gemini-2.5-flash-lite`           |
| openai      | `gpt-5.4-nano`, `gpt-5.4-mini` (HTTP 400)                                                     | `gpt-4.1-nano/mini`, `gpt-4o-mini`, `gpt-4.1`, `gpt-4o`, `gpt-5-chat-latest`, `gpt-5-nano`                          | `gpt-4.1-nano`                    |
| anthropic   | `claude-3-5-haiku-latest`, `claude-3-5-sonnet-latest`, `claude-3-opus-latest` (404 upstream)  | `claude-haiku-4-5`, `claude-sonnet-5`, `claude-opus-4-8`, `claude-sonnet-4-6`, `claude-opus-4-6`, `claude-fable-5` | `claude-haiku-4-5`                |
| openrouter  | `claude-3.5-*`, `gemini-flash-1.5`, `mistral-7b`, `mixtral-8x7b`                              | `llama-4-scout`, `claude-haiku-4.5`, `claude-sonnet-4.6`, `gemini-2.5-flash/lite`, `mistral-small-3.2-24b`         | `meta-llama/llama-3.3-70b-instruct` |

Auto-migración incluida: `PollingCollector._check_ai_model_availability()` se ejecuta cada 24 h y mueve a los usuarios cuyo modelo configurado haya sido retirado a la recomendación reemplazo, con una notificación `ai_model_migrated` explicando qué pasó.

---

## 🙏 Acknowledgments

Agradecimiento especial a los miembros de la comunidad que dieron forma a esta release con diseños concretos, reports de campo y pruebas:

- **[@JF_Car](https://github.com/JF_Car)** — propuso el layout en árbol del nuevo diagrama Network Flow para que se lea correctamente en dispositivos móviles.
- **[@ghosthvj](https://github.com/ghosthvj)** — contribuyó el diseño de las nuevas tarjetas de **Physical Disks** y **Physical Interfaces**.
- **[@riglesias](https://github.com/riglesias)**, **[@princo56](https://github.com/princo56)** y **[@jonatanc](https://github.com/jonatanc)** — probaron el ciclo beta end-to-end y aportaron las sugerencias que cerraron la mayoría de los gaps visibles para el usuario.

Y a cada usuario que abrió una issue, comentó en [GitHub Discussions](https://github.com/MacRimi/ProxMenux/discussions), reportó un bug por el canal comunitario, o simplemente pasó a decir qué funcionaba y qué no en su hardware — la mayor parte de los fixes internos de esta release empezaron como uno de esos reports. Que sigan viniendo.

---

## 2026-06-02

### Nueva versión ProxMenux v1.2.2 — *Consolidación estable del ciclo v1.2.1.x*

Release estable que lleva al canal principal las cuatro prereleases del ciclo **v1.2.1.x** en un solo movimiento. El trabajo a lo largo de esas cuatro betas se centró en tres temas: hacer del Health Monitor algo realmente configurable en lugar de solo observable (thresholds por categoría, duraciones de dismiss por evento, un audit log de supresiones activas), expandir el stack de notificaciones para cubrir alrededor de 80 servicios a través de Apprise mientras se persisten eventos durante las Quiet Hours, y convertir el propio proceso del Monitor en un ciudadano del sistema más silencioso y predecible en hosts idle. Por encima de eso, esta release entrega detección automática de updates en contenedores LXC, una reescritura end-to-end del instalador de Coral TPU con los últimos drivers upstream, y una larga lista de fixes visibles para el usuario — handshake del terminal HTTPS, detección de kernel updates en PVE 9.x, flujo del instalador NVIDIA en Alpine LXC, gestión del audio acompañante en passthrough de GPU mixta, y varias optimizaciones runtime en los bucles de scan del Monitor. Cinco contribuciones de código directas de la comunidad shipean junto con esta release ([@jcastro](https://github.com/jcastro) ×5, [@pespinel](https://github.com/pespinel) ×1) y el trabajo de GPU passthrough lo impulsaron los reports detallados de campo de [@ghosthvj](https://github.com/ghosthvj) — ver los Acknowledgments al final.

---

## 🩺 Health Monitor — Configurable, granular, auditable

Tres piezas acopladas que juntas permiten al usuario ajustar el Health Monitor a la envoltura real de su host en lugar de trabajar alrededor de sus defaults, y gestionar dismisses con el mismo control fino que ya tienen sobre el resto del dashboard.

### Thresholds Warning / Critical por categoría

Cada check que corre el Health Monitor está parametrizado por un par de números — un *Warning* y un *Critical* — y ambos están ahora expuestos bajo **Settings → Health Monitor Thresholds**. Los defaults que shipean con ProxMenux son razonables para el host Proxmox medio, pero cada entorno tiene su propia envoltura:

- Un homelab pequeño con un único SSD quiere paginar antes en capacidad (75 / 90 %) para dejar margen a snapshots.
- Un nodo de datacenter con almacenamiento Ceph redundante puede ser mucho más relajado con los warnings de memoria (un working set del 90 % es normal con ZFS ARC).
- Un mini-PC refrigerado pasivamente necesita thresholds de temperatura más bajos que un servidor con refrigeración forzada — misma clase de disco, distinta envoltura física.

Los cambios surten efecto en el siguiente scan — el Health Monitor relee los valores desde `/usr/local/share/proxmenux/health_thresholds.json` en cada ciclo, sin restart del servicio. Los mismos números también alimentan los rangos de color de cada widget del dashboard (barras de almacenamiento, anillos de CPU/memoria, chips de temperatura, el punto del modal de disco), de forma que la clasificación visual en cualquier punto del Monitor mapea a un rango definido respecto al par configurado.

### Duración de dismiss por evento con badge Permanent

El botón *Dismiss* en cada alerta del Health Monitor abre ahora un pequeño dropdown con tres opciones:

- **24 hours** — default anterior, se comporta exactamente como antes
- **7 days** — útil para una condición temporal de la que no quieres oír durante una migración de una semana
- **Permanently** — silencia este `error_key` concreto indefinidamente

Los dismisses permanentes se persisten con `suppression_hours = -1` en la base de datos de persistencia, nunca re-emiten, nunca re-notifican y se marcan con un badge ámbar **Permanent** distinto en el Health Monitor para que el usuario siempre sepa qué alertas están silenciadas intencionadamente. La infraestructura backend para el centinela permanente ya existía — solo le faltaba a la UI una forma de fijarlo. El contrato de API es pequeño y backwards-compatible: `POST /api/health/acknowledge` acepta un campo body opcional `suppression_hours` (entero positivo para horas, `-1` para permanente); omitirlo preserva el comportamiento previo y usa la supresión configurada de la categoría. Un segundo endpoint nuevo `POST /api/health/un-acknowledge {error_key}` limpia un acknowledgment previamente registrado para que la alerta vuelva a ser elegible para dispararse — usado por el panel Active Suppressions abajo.

### Panel Active Suppressions en Settings

Una nueva sección dentro de **Settings → Health Monitor**, justo debajo de las duraciones de supresión por categoría, lista cada alerta actualmente silenciada — tanto los dismisses con tiempo limitado (con un badge *22h remaining* / *6d remaining*) como los permanentes (con el badge ámbar *Permanent* del dashboard). Cada fila lleva el `error_key`, la categoría, la severidad, el timestamp en que se registró el dismiss, y un botón **Re-enable** que limpia el acknowledgment server-side. Los re-enables están **encolados** — pulsar el botón marca la fila en verde con texto tachado y cambia el botón a *Undo*, y el `POST /api/health/un-acknowledge` real solo se dispara cuando el usuario pulsa **Save**, de modo que un lote de re-enables se entrega atómicamente junto a cualquier cambio pendiente de dropdown por categoría. La acción está protegida por el toggle de *Edit* del Health Monitor en la parte superior de la card. Los dismisses permanentes **solo pueden revertirse desde aquí** — el dashboard no expone intencionadamente un affordance per-alerta de un-dismiss para evitar re-enables accidentales, por lo que el panel de Settings es la superficie deliberada de auditoría + revert para ellos. La lista también se refresca automáticamente cuando se hace un dismiss de una alerta desde el modal del Health Monitor mientras la página de Settings ya está abierta, vía un evento `health-suppression-changed` del navegador más listeners en `window focus` y `document visibilitychange`.

### Tiers de severidad de Disk I/O

Una ventana deslizante de 24 h clasifica ahora los errores ATA / SCSI de dmesg en tres buckets: silencioso (0–10 eventos transitorios), WARNING (11–100) y CRITICAL (100+, o cualquier error duro como UNC / Buffer I/O / Sense Key Hardware Error). Los días tranquilos se quedan tranquilos, pero un único evento de Buffer I/O sigue paginando inmediatamente.

---

## 📨 Canal de notificación Apprise — Paridad completa de features

La integración Apprise que aterrizó como un adapter básico en 1.2.1.4-beta se ha graduado a paridad completa con los canales nativos. Una sola URL de Apprise llega ahora a alrededor de 80 servicios de notificación (Pushover, ntfy, Slack, Matrix, mailto, signal, Pushbullet, Mattermost, Microsoft Teams vía webhooks, …) sin que ProxMenux necesite un adapter dedicado para cada uno. La pestaña Apprise en Notifications expone los mismos controles que Telegram, Gotify, Discord y Email:

- El bloque **Notification Categories** completo — las mismas 10 categorías con sus sub-toggles por evento, idéntico a los otros canales
- **Quiet Hours** — ventana start/end por canal, con el mismo comportamiento de buffering (los eventos disparados durante la ventana se persisten en SQLite y se liberan como un resumen agrupado cuando la ventana cierra, en lugar de dropearse silenciosamente)
- **Daily Digest** — entrega opt-in de un resumen una vez al día a una hora elegida

El filtrado per-channel del backend ya aplicaba genéricamente a cada canal incluyendo Apprise vía el bloque `channel_overrides` — la UI simplemente no estaba surfaceando los controles.

Tres fixes de fiabilidad shipean junto, todos surfaceados después del rollout beta inicial:

1. **Mobile overflow** en viewports estrechos. La fila de Apprise URL solía romper el diseño — el placeholder empaquetaba cuatro URLs de ejemplo completas en una línea y los `<code>` inline de los ejemplos no tenían regla `break-all`. El placeholder es ahora un único ejemplo conciso (`tgram://bottoken/ChatID`), el wrapper del input URL fuerza `min-w-0 / flex-1 / shrink-0` en sus children, y el párrafo de ejemplos usa `break-all min-w-0` para que envuelva limpiamente a cualquier ancho.

2. **Regresión del whitelist backend** que rechazaba Apprise con HTTP 400. El conjunto de canales hardcodeado del validador de notifications-test (`{telegram, gotify, discord, email, all}`) tenía a `apprise` ausente, por lo que cada test o send de Apprise devolvía `400 Invalid channel` antes de que la librería fuera siquiera invocada. El whitelist se deriva ahora en vivo desde `notification_channels.CHANNEL_TYPES`, de forma que añadir una nueva implementación de canal en el futuro no puede regresionar silenciosamente este validador otra vez.

3. **Error reporting opaco** cuando el destino devolvía una respuesta no-2xx. Cuando un destino (`jsons://`, `ntfy://`, `slack://`, …) rechazaba el payload, el usuario solo veía un mensaje genérico *"Apprise rejected the notification (transport failure)"*. El canal captura ahora el logger interno de Apprise durante `notify()` y surfacea el HTTP status code real más el response body del destino (capado a 300 caracteres) — de forma que un beta tester debuggeando un webhook custom puede ver inmediatamente si el servidor upstream está rechazando su schema de payload.

---

## 📦 Detección de updates en LXC

Una nueva sección dedicada en **Settings** (entre *Health Monitor Thresholds* y *Notifications*) con un único toggle que protege el scan per-CT de `apt list --upgradable` / `apk list -u` end-to-end. Default ON. Cuando está OFF el scan para completamente (sin llamadas `pct exec`), cada entrada `type=lxc` se purga inmediatamente del registry de managed-installs, y el toggle de notificación correspondiente en *Notifications → Services* desaparece de la UI mientras preserva su preferencia almacenada.

El checker lee también el `mtime` de la caché de metadata del package-manager de cada CT y dispara `apt-get update` / `apk update` desde fuera vía `pct exec` si tiene más de 24 h, con timeout de 60 s y fallo silencioso. Los CTs appliance long-running cuyas cachés estaban meses obsoletas surfacean por fin su backlog real upstream — un CT Debian 12 con caché de 524 días pasó de "0 updates" a "117 (12 security)" en hardware de lab.

---

## 🐧 Coral TPU en LXC — Últimos drivers upstream

El instalador de Coral para LXC (`scripts/gpu_tpu/install_coral_lxc.sh`) se ha reescrito end-to-end para instalar el **último driver `gasket-dkms` upstream** y el **último runtime `libedgetpu1`** (220 líneas añadidas, 150 eliminadas). Los módulos Coral M.2 / mPCIe que antes fallaban al compilar en kernels PVE 9 ahora instalan y bindean limpiamente. Las notificaciones de update registry-driven que aterrizaron en 1.2.1.2 mantienen ambos paquetes frescos en adelante: la pestaña Hardware + Notifications señalizan cuando feranick/gasket-driver publica una release nueva, y el runtime `libedgetpu1` tracked vía `apt` recibe el flujo estándar de System Updates.

El **path de uninstall del instalador Coral** acompañante también aterriza en este ciclo — espejando el flujo NVIDIA para que una instalación Coral pueda revertirse limpiamente si el usuario re-despliega el host sin aceleración TPU.

---

## ⚡ Optimizaciones de rendimiento del Monitor

Una corrida de strace + sampling de 10 minutos sobre un host live surfaceó tres sitios donde el scanner de background del Monitor estaba spawning subprocesos más agresivamente de lo necesario. Los tres están arreglados en 1.2.2:

### Tormenta de subprocesos fail2ban
En hosts donde `fail2ban-client` no estaba instalado, el wrapper de caché alrededor de `_f2b_get_banned_ips()` solo actualizaba su timestamp en éxito. Cada request HTTP al dashboard caía a través del check de caché y disparaba un `execve("fail2ban-client", ...)` fresco que inmediatamente fallaba con `ENOENT` — 250+ llamadas `execve` fallidas en una ventana de 10 minutos. `shutil.which('fail2ban-client')` se resuelve ahora **una vez** al cargar el módulo y el timestamp de caché se actualiza incondicionalmente. Los hosts sin Fail2Ban tienen ahora cero syscalls de `fail2ban-client` por request.

### Colisión del scheduler de smartctl
El polling de temperatura SMART de discos, la lectura de temperatura CPU y la probe de latency solían dispararse en el mismo offset dentro de cada minuto, produciendo un spike medible de CPU / IO cuando todos sus subprocesos spawneaban juntos. Las polls están ahora staggered (latency primero, luego temperatura CPU, luego SMART de disco) preservando la cadencia per-disco de 60 s — el spike ha desaparecido, el CPU total bajo carga no cambia.

### Subproceso de inventario LXC
El mount monitor solía llamar `lxc-info -n <vmid> -p` por cada CT corriendo solo para obtener su PID init. Ahora lee `/proc/<lxc-start-pid>/task/<lxc-start-pid>/children` directamente y solo cae a `lxc-info` cuando la lectura de `/proc` falla. Un subproceso por CT por ciclo de scan eliminado — medible en hosts con 20+ contenedores.

---

## 🔌 Handshake del terminal HTTPS

Cada modal de terminal en el Monitor (terminal del dashboard, terminal LXC, terminal de scripts) solía fallar con *WebSocket connection error* en hosts donde HTTPS estaba habilitado. La root cause era específica al path `gevent + SSL`: el `WebSocketHandler` de gevent-websocket estaba apilado sobre la implementación de protocolo de flask-sock, por lo que el servidor emitía **dos** cabeceras `HTTP/1.1 101 Switching Protocols` consecutivas y el navegador cerraba la conexión como un frame corrupto. Quitar el argumento explícito `handler_class=WebSocketHandler` restaura una única respuesta 101 y el handshake completa con normalidad. El fix es invisible para usuarios corriendo en HTTP plano — no estaban afectados — pero desbloquea cada install fronteada por HTTPS (reverse proxies, deployments con certificate-managed, cualquier cosa detrás de nginx/Traefik).

Adicionalmente, el panel de terminal solía perder su conexión WebSocket cuando el usuario activaba la feature de auto-traducción del navegador (los prompts "translate this page" de Chrome / Edge / Safari). El traductor mueve nodos del DOM que React aún mantiene como refs, y el componente WebSocket React se rompe porque su ref de contenedor apunta a un nodo movido. Añadido `translate="no"` en los divs contenedores del terminal para que el traductor salte el tty embebido por completo — las traducciones en el resto de la página siguen funcionando.

---

## 🐧 Health Monitor — Detección de kernel updates en PVE 9.x (#208)

En hosts Proxmox VE 9.x, la fila *System Updates → Kernel / PVE* reportaba "Kernel/PVE up to date" incluso cuando un update para el kernel corriendo estaba esperando upstream. Tres causas combinadas, tres fixes combinados:

1. **La lista de prefijos de kernel-packages** incluye ahora `proxmox-kernel-*` y `proxmox-firmware-*` — PVE 9.x shipea kernels bajo `proxmox-kernel-`, no el prefijo `pve-kernel-` de 7.x / 8.x. El regex anterior nunca matcheaba los paquetes nuevos y por tanto nunca flagueaba ningún update de kernel en 9.x.

2. **El dry-run cambió de `apt-get upgrade --dry-run` a `apt-get dist-upgrade --dry-run`**. PVE 9 shipea kernel updates empaquetados como instalaciones nuevas (no como upgrades directas de un paquete existente), y el `upgrade --dry-run` plano no considera nuevas instalaciones en absoluto. `dist-upgrade --dry-run` sí.

3. **La detección del kernel corriendo** lee ahora `uname -r` y flaguea un update como *running-kernel update* cuando el paquete matchea la release corriendo exactamente o su meta-package de branch (p. ej. `proxmox-kernel-6.14` para un host en `6.14.11-4-pve`). El texto de la fila distingue *"Running kernel update available (reboot required)"* de *"N kernel update(s) available (none for running kernel)"* para que el usuario sepa si necesita reboot o solo instalar.

---

## 🟢 Instalador NVIDIA

Varias mejoras impulsadas por los reports detallados de campo de [@ghosthvj](https://github.com/ghosthvj) sobre configuraciones de GPU mixta (ver Acknowledgments):

- **Ventana de compatibilidad de kernel** — el menú de versiones respeta ahora el rango de drivers compatibles del kernel corriendo, ofreciendo solo branches que no fallarán al compilar contra el kernel del host.
- **Soporte Alpine LXC** — el install de userspace container-side se reescribió para que succeda en hosts Alpine; la detección de espacio libre funciona fiablemente en todos los layouts de almacenamiento (LVM-thin, ZFS, directory, etc).
- **NVENC patch awareness** — cuando el host tiene el patch NVENC aplicado, el menú de versiones se estrecha a drivers soportados por el patch para que reinstalar nunca lo pierda silenciosamente.
- **Feedback de uninstall** — el path de uninstall reporta ahora un mensaje claro de completación en lugar de volver al menú en silencio.

---

## 🌐 Sitio de documentación — Migración i18n completa

El sitio de documentación acompañante (proxmenux.com) shipea ahora bajo URLs prefijadas por locale (`/en/...` y `/es/...`) con la plumbing de next-intl. Cada doc page es bilingüe — 107 páginas traducidas al español (sin placeholders copy-of-English). El root `/` redirige a `/en/` vía meta-refresh + JS para que la URL apex siga resolviendo a algo útil. Los RSS feeds funcionan per-locale en `/en/rss.xml` y `/es/rss.xml`, con el canonical `/rss.xml` conservado para backwards compatibility con suscriptores de feed existentes. La búsqueda client-side está wireada vía **Pagefind** — el índice se construye fresh en cada deploy de CI desde el HTML output final y se descarga fragmentariamente por el cliente, así que la búsqueda funciona sin un servidor backend.

Nuevas páginas de documentación cubren la sección **Active Suppressions** en la pestaña Settings y el **dropdown Dismiss por evento** en el modal del Health Monitor, ambas con capturas reflejando la nueva UI.

---

## 🔧 Otras mejoras

- **Sección AI Enhancement en Notifications** — reescrita de una fila uppercase atenuada que los testers consistentemente scrolleaban sin ver, a un label foreground normal-case con un icono `Sparkles` líder y un badge persistente (verde *Active* cuando IA está habilitada, neutro *Optional* cuando no lo está) para que la feature sea descubrible independientemente del estado.
- **Monitorización de temperatura de discos** — readings mejorados, caching más inteligente entre probes SMART, y un modal de historia rediseñado que abre a 24 h por defecto con estadísticas min / avg / max.
- **Detección de updates de funciones post-install** — el Monitor trackea optimizaciones ProxMenux instaladas (Log2Ram, Memory Settings, System Limits, Logrotate, …) y notifica cuando hay una versión más nueva disponible, con apply one-click desde Settings.
- **Flujo de update de Secure Gateway (Tailscale)** — update one-click de Tailscale desde Settings con indicadores Last-checked / Installed / Latest y notificación cuando se publica una nueva versión.
- **Menú Helper-Scripts** — context más rico e información útil para cada entrada, haciendo más fácil saber qué hace cada script antes de ejecutarlo.
- **Wording de agregación burst** — los resúmenes burst reportan ahora solo los eventos *adicionales* que llegaron después de la alerta individual inicial, de forma que el usuario ya no ve el primer evento contado dos veces.
- **Clasificador de errores conocidos** — regex con word-boundary en patrones ATA / UNC para que mensajes de kernel como `nvidia_uvm:FatalError` ya no se clasifiquen mal como problemas de cable ATA.
- **Errores de control de VM / CT** — start / stop / restart fallido surfacea ahora el stderr real de `pvesh` (p. ej. *"no space left on device"*) en el toast de la UI y dispara una notificación `vm_fail` / `ct_fail`, en lugar del bare 500 INTERNAL SERVER ERROR que el usuario solía ver.
- **Path de apply de log2ram** — el flujo auto / update reinicia ahora log2ram después de escribir el nuevo size, de forma que un `512M` configurado realmente surte efecto en el tmpfs corriendo sin restart manual.
- **PVE webhook URL** — el webhook de notificación sigue ahora automáticamente el estado SSL activo, cambiando entre `http://` y `https://` cuando toggleas HTTPS en el panel.
- **Cascada de 401 frontend** — la login screen ya no se traga un 401 para siempre tras un estado breve de token rancio; la flag de dedup se limpia al mount y al login exitoso.

---

## 🙏 Acknowledgments

Esta release incluye contribuciones de código directas de la comunidad y una cantidad sustancial de feedback que dio forma al diseño. Particular agradecimiento a:

### Contributors de código

**[@jcastro](https://github.com/jcastro)** entregó cinco mejoras directas que shipean con v1.2.2:

- **Selección de ISOs de VM desde todos los almacenamientos ISO** — nuevo helper compartido `scripts/global/iso_storage_helpers.sh` más integración en `vm_creator.sh`, `select_linux_iso.sh` y `select_windows_iso.sh`. El picker de ISO lee ahora desde cada almacenamiento Proxmox tagueado como ISO content en lugar de estar pinned a `local`. Commit [`092b548d`](https://github.com/MacRimi/ProxMenux/commit/092b548d).
- **Selector de canal de release en Settings** — un menú proper bajo `scripts/menus/config_menu.sh` para flipear entre los canales de install estable y beta in-place, con la gestión correcta de `version.txt` / `beta_version.txt` en cada lado. Commit [`f8a8c43d`](https://github.com/MacRimi/ProxMenux/commit/f8a8c43d).
- **ZFS autotrim en el auto post-install** — `auto_post_install.sh` habilita ahora `autotrim=on` en pools ZFS root por defecto (con el disable correspondiente en el path de uninstall), de forma que installs SSD-backed reclaman espacio liberado sin intervención manual. Commit [`8877f987`](https://github.com/MacRimi/ProxMenux/commit/8877f987).
- **Detección de webhook loopback + handoff de update** — `flask_notification_routes.py` clasifica correctamente webhooks de `127.0.0.1` / `localhost` como loopback, y el handoff de update del script `menu` ya no flackea en edge cases. Commit [`70ab072c`](https://github.com/MacRimi/ProxMenux/commit/70ab072c).
- **Figurine bumped a 2.0.0** — refresh del banner tool en `customizable_post_install.sh`, con la página de docs actualizada para matchear. Commit [`aba94028`](https://github.com/MacRimi/ProxMenux/commit/aba94028).

**[@pespinel](https://github.com/pespinel)** arregló una regresión del beta-installer que rompía los paths de servicio tras el move al nuevo layout runtime — `install_proxmenux_beta.sh` resuelve ahora los paths correctos de la unit systemd en first install y en update. Commit [`0daab74a`](https://github.com/MacRimi/ProxMenux/commit/0daab74a).

### Field reports que dieron forma al trabajo de GPU + Coral

Los reports detallados y sugerencias de **[@ghosthvj](https://github.com/ghosthvj)** sobre el flujo de hardware passthrough impulsaron las mejoras de scripts de GPU en esta release. Los fixes del instalador NVIDIA, el hardening del lifecycle de GPU + audio acompañante en `switch_gpu_mode.sh`, y el checklist de audio-companion iGPU en `add_gpu_vm.sh::detect_optional_gpu_audio` empezaron todos desde sus reports de edge cases que los paths de código previos manejaban pobremente.

### Todos los demás

Un gracias enorme a cada usuario que abrió un issue en GitHub, comentó en [GitHub Discussions](https://github.com/MacRimi/ProxMenux/discussions), reportó un bug en el canal de la comunidad, o pasó a compartir qué funcionaba y qué no en su hardware. **Muchas de las mejoras internas en esta release — el stagger del scheduler de smartctl, el fix de caché de fail2ban, el reemplazo `lxc-info /proc`, el handshake del terminal HTTPS, la detección de kernel-update en PVE 9.x, todo el wiring de Apprise — empezaron como un report de alguien encontrándose con el problema.** Seguid llegando.

---


## 2026-04-20

### Nueva versión ProxMenux v1.2.1 — *SR-IOV Awareness & GPU Passthrough Hardening*

Release puntual sobre **v1.2.0** que aborda tres áreas reportadas por la comunidad y que necesitaban arreglo antes del siguiente ciclo estable: reconocimiento completo de SR-IOV en todo el subsistema GPU/PCI, gestión robusta de los dispositivos de audio acompañantes de la GPU durante el attach y detach de passthrough (Intel iGPU con audio del chipset, tarjetas discretas con audio HDMI, VMs con GPU mixta), y fixes de compatibilidad para los proveedores de notificaciones con IA (endpoints custom OpenAI-compatible tipo LiteLLM/MLX/LM Studio, modelos de razonamiento de OpenAI, y modelos thinking de Gemini 2.5+/3.x). También incluye mejoras de calidad de vida en el instalador NVIDIA, el Monitor de salud de discos, y los helpers de ciclo de vida de LXC usados por los wizards de passthrough.

---

## 🎛️ SR-IOV Awareness en todo el subsistema GPU

Intel `i915-sriov-dkms` y AMD MxGPU dividen la Physical Function (PF) de una GPU en Virtual Functions (VFs) que pueden asignarse de forma independiente a LXCs y VMs. Anteriormente ProxMenux no tenía reconocimiento alguno de SR-IOV: trataba VFs y PFs de manera idéntica, lo que podía reescribir `vfio.conf` con el vendor:device ID de la PF, colapsar el árbol de VFs en el siguiente arranque, y dejar a los usuarios sin poder iniciar sus guests. Se ha auditado y endurecido cada ruta que pudiera alterar un árbol de VFs activo.

### Helpers de detección
- Nuevos `_pci_is_vf`, `_pci_has_active_vfs`, `_pci_sriov_role`, `_pci_sriov_filter_array` en `scripts/global/pci_passthrough_helpers.sh`
- Equivalentes HTTP/JSON en la ruta Flask de GPU — la UI del Monitor lee el estado VF/PF directamente desde sysfs (`physfn`, `sriov_totalvfs`, `sriov_numvfs`, `virtfn*`)

### Pre-start hook (`gpu_hook_guard_helpers.sh`)
El guard pre-start de las VMs ahora reconoce Virtual Functions. Tanto la rama de sintaxis slot-only (que solía iterar todas las funciones del slot y exigir `vfio-pci` en todas) como la rama full-BDF saltan las VFs, de modo que Proxmox puede realizar su rebind vfio-pci por VF con normalidad. El falso bloqueo "GPU passthrough device is not ready" en VMs SR-IOV ha desaparecido.

### Los scripts de mode-switch rechazan operaciones SR-IOV
`switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh`, `add_gpu_vm.sh`, `add_gpu_lxc.sh`, `vm_creator.sh`, `synology.sh`, `zimaos.sh` y `add_controller_nvme_vm.sh` rechazan ahora las VFs y las PFs con VFs activas antes de tocar la configuración del host. Un dialog claro "SR-IOV Configuration Detected" explica la situación. Para los wizards invocados en mitad de flujo (creadores de VM) el mensaje se entrega por `whiptail` para que interrumpa limpiamente, seguido de una línea `msg_warn` por dispositivo para dejar rastro en el log.

### Nuevo estado "SR-IOV active" en la UI del Monitor
La tarjeta GPU de la página Hardware gana un tercer estado visual con un color teal dedicado, una pill in-line `SR-IOV ×N` (o `SR-IOV VF` para una Virtual Function), y ramas LXC y VM en discontinuo/atenuadas. El botón Edit se oculta porque el estado está gestionado por hardware.

![SR-IOV active card and modal](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/sriov-indicator.png)

### Modal dashboard para GPUs SR-IOV
Al abrir el modal de una Physical Function con VFs activas se muestra ahora:
- Banner de métricas agregadas ("Metrics below reflect the Physical Function, aggregate across N VFs")
- Telemetría normal en tiempo real de la GPU para la PF
- Una tabla **Virtual Functions**, una fila por VF, con el driver actual (`i915`, `vfio-pci`, unbound) y la VM o LXC específica que la consume, incluyendo el estado running/stopped — los consumidores se descubren cruzando entradas `hostpci` y líneas de mount `/dev/dri/renderDN` contra el BDF de la VF y el nodo DRM render

Al abrir el modal de una Virtual Function se muestran su PF padre (clickable para navegar de vuelta al modal de la PF), el driver actual y el consumidor.

### El popup de VM Conflict Policy ya no se dispara para VFs de SR-IOV
La regex en `detect_affected_vms_for_selected` casaba el slot (`00:02`) contra VMs que tenían una VF (`00:02.1`) asignada, produciendo un dialog confuso "Keep GPU in VM config". Con el gate SR-IOV upstream, el flujo nunca llega a ese camino de código para slots SR-IOV.

---

## 🔊 GPU + Audio Passthrough — Hardening de ciclo de vida completo

Una ronda de fixes en torno a cómo el passthrough de GPU gestiona su dispositivo de audio acompañante. Anteriormente, solo se recogía automáticamente el hermano `.1` de una GPU discreta; el passthrough de iGPU Intel a una VM — donde el audio vive separado en el chipset en `00:1f.3` y no en `00:02.1` — se saltaba silenciosamente. En el detach, el viejo `sed` que limpiaba líneas hostpci por substring de slot también podía eliminar una GPU no relacionada cuyo BDF contuviera el slot buscado como substring (p. ej. el slot `00:02` casando dentro de `0000:02:00.0`). Ambos caminos son ahora robustos.

### Checklist de audio-companion de iGPU en el attach
`add_gpu_vm.sh::detect_optional_gpu_audio` mantiene la fast path de auto-include para el clásico hermano `.1` (NVIDIA / AMD discretas con audio HDMI en la tarjeta). Cuando no existe audio `.1`, el script ahora:
- Escanea sysfs en busca de cada controlador PCI de audio del host
- Salta cualquier cosa ya cubierta por el IOMMU group de la GPU
- Pregunta al usuario mediante un `_pmx_checklist` (`dialog` en modo standalone, `whiptail` en modo wizard llamado desde `vm_creator`/`synology`/`zimaos`) qué controladores de audio pasar junto con la GPU
- Muestra cada entrada con su driver actual en el host (`snd_hda_intel`, `snd_hda_codec_*`, etc.) para que la decisión sea informada
- Por defecto **none** — el usuario opta activamente por incluirlos

### Cascada de audio huérfano en el detach
Cuando el usuario elige "Remove GPU from VM config" durante un mode switch, los scripts hacen ahora un seguimiento con limpieza dirigida:
- `switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh` y `add_gpu_vm.sh::cleanup_vm_config` (limpieza de la VM origen en el flujo "move GPU") llaman todos al helper compartido `_vm_list_orphan_audio_hostpci`
- El helper usa un escaneo en dos pasadas del config de la VM: pasada 1 registra las bases de slot de las entradas hostpci display/3D; pasada 2 clasifica las entradas de audio y **salta cualquier audio cuyo slot aún tenga un hermano display en la misma VM** — protegiendo el audio HDMI de otras dGPUs que queden en la VM
- Antes el simple match por substring habría marcado el `02:00.1` de NVIDIA como huérfano al hacer detach de una iGPU Intel en `00:02.0`
- El flujo interactivo de switch confirma las eliminaciones con un checklist de `dialog` (por defecto ON). La variante web hace auto-remove sin preguntar — el runner no tiene buena forma de renderizar un checklist — y loguea cada BDF que ha tocado

### Extensión de la cascada a vfio.conf
Para cada audio eliminado por la cascada, los scripts de switch-mode comprueban ahora si su BDF sigue referenciado por cualquier otra VM vía `_pci_bdf_in_any_vm`. Si nada más lo usa, el `vendor:device` se añade a `SELECTED_IOMMU_IDS` antes de que se ejecute el update de `/etc/modprobe.d/vfio.conf`. Eso cierra el bucle para el caso de la iGPU Intel: `8086:51c8` (PCH HD Audio) se retira ahora de `vfio.conf` junto con `8086:46a3` (iGPU) cuando ambos salen del modo VM y ninguna otra VM los referencia. Si otra VM aún usa el audio, el ID se conserva deliberadamente — sin efectos secundarios rompedores sobre otras VMs. `add_gpu_vm.sh` NO extiende la limpieza en el flujo *move*, porque la GPU sigue en uso en otro sitio y sus IDs deben permanecer.

### Regex precisa de eliminación de hostpci
Cada `sed` inline usado para hacer detach de una GPU del config de una VM casaba antes el slot como substring libre:
```
/^hostpci[0-9]+:.*${slot}/d
```
Para `slot=00:02` ese patrón casa la substring dentro de `0000:02:00.0` (una dGPU NVIDIA no relacionada en el slot `02:00`) y borraría ambas tarjetas. El fix ancla el match a la forma BDF real:
```
/^hostpci[0-9]+:[[:space:]]*(0000:)?${slot}\.[0-7]([,[:space:]]|$)/d
```
Aplicado en `switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh` y `add_gpu_vm.sh::cleanup_vm_config`. El helper basado en awk en `vm_storage_helpers.sh::_remove_pci_slot_from_vm_config` (usado por los wizards NVMe) ya usaba el patrón correcto y no necesitó cambios.

---

## 🤖 Compatibilidad de proveedores de IA — OpenAI-Compatible, modelos Reasoning y Thinking

Tres fixes coordinados que desbloquean categorías de modelos previamente rechazadas por el pipeline de mejora de notificaciones.

### Endpoints OpenAI-compatible
LiteLLM, MLX, LM Studio, vLLM, LocalAI, Ollama-proxy — el `list_models()` del proveedor exigía antes `"gpt"` en cada nombre de modelo, así que los setups locales sirviendo `mlx-community/...`, `Qwen3-...`, `mistralai/...` veían una lista de modelos vacía. Cuando se establece una Custom Base URL, la comprobación de substring `"gpt"` se omite ahora y `EXCLUDED_PATTERNS` (embeddings, whisper, tts, dall-e) es el único filtro. La capa de ruta Flask también deja de intersectar el resultado contra `verified_ai_models.json` para endpoints custom — la lista verificada solo describe los IDs oficiales de modelo de OpenAI y estaba borrando cada modelo local que el usuario realmente servía.

### Modelos reasoning de OpenAI
`o1`, `o3`, `o3-mini`, `o4-mini`, `gpt-5`, `gpt-5-mini`, `gpt-5.1`, `gpt-5.2-pro`, `gpt-5.4-nano`, etc. (excluyendo las variantes `*-chat-latest`) usan un contrato API más estricto: `max_completion_tokens` en lugar de `max_tokens`, sin `temperature`. Enviar los parámetros clásicos de chat producía HTTP 400 Bad Request para todos ellos. Un detector en `openai_provider.py` bifurca ahora el payload en consecuencia y establece `reasoning_effort: "minimal"` — por defecto estos modelos gastan su presupuesto de output en razonamiento interno y devuelven una respuesta vacía para la breve petición de traducción de notificación.

### Modelos thinking de Gemini 2.5+ / 3.x
`gemini-2.5-flash`, `2.5-pro`, `gemini-3-pro-preview`, `gemini-3.1-pro-preview`, etc. tienen "thinking" interno activado por defecto. Con el pequeño presupuesto de tokens usado para el enriquecimiento de notificaciones (≤250 tokens), el presupuesto de thinking consumía toda la asignación y el modelo devolvía output vacío con `finishReason: MAX_TOKENS`. `gemini_provider.py` establece ahora `thinkingConfig.thinkingBudget: 0` para variantes no-`lite` de 2.5+ y 3.x, de modo que los tokens disponibles van a la respuesta visible al usuario. Las variantes lite (sin thinking activado) quedan intactas.

---

## 📋 Refresh de Verified AI Models

`AppImage/config/verified_ai_models.json` refrescado para los proveedores re-testeados contra APIs en vivo. La nueva herramienta privada de mantenimiento (mantenida fuera de la AppImage) re-ejecuta un test estandarizado de translate+explain contra cada modelo que anuncia cada proveedor, clasifica pass / warn / fail, e imprime un snippet JSON listo para pegar. Re-ejecutar antes de cada release de ProxMenux para mantener la lista al día.

| Provider | New recommended | Notes |
|----------|-----------------|-------|
| **OpenAI** | `gpt-4.1-nano` | `gpt-4.1-nano`, `gpt-4.1-mini`, `gpt-4o-mini`, `gpt-4.1`, `gpt-4o`, `gpt-5-chat-latest`, más `gpt-5.4-nano` / `gpt-5.4-mini` desde 2026-03. Snapshots con fecha y modelos legacy excluidos. Modelos reasoning soportados por el código pero no listados por defecto — más lentos / más caros sin mejorar la calidad de las notificaciones |
| **Gemini** | `gemini-2.5-flash-lite` | `gemini-2.5-flash-lite`, `gemini-2.5-flash` (funciona ahora), `gemini-3-flash-preview`. Aliases `latest` omitidos intencionadamente — resolvían a modelos distintos entre ejecuciones y producían timeouts en algunas regiones. Las variantes Pro rechazan `thinkingBudget=0` y son excesivas para traducción de notificaciones |
| Groq / Anthropic / OpenRouter | *sin cambios* | Marcados con un `_note` — se re-verificarán en cuanto haya keys disponibles |

---

## 🩺 Monitor de salud de discos — Persistencia de observaciones en el journal watcher

Un bug latente en `notification_events.py::_check_disk_io` hacía que los errores de I/O del kernel en tiempo real capturados por el journal watcher se superficiaran como notificaciones pero nunca se escribieran en la tabla permanente de observaciones por disco. En la práctica el escaneo paralelo periódico de dmesg solía registrar la observación poco después, pero bajo casos límite de timing (ventana de dmesg obsoleta, restart de servicio justo después del error, rotación de buffer) la observación podía perderse.

El journal watcher registra ahora la observación antes del gate de cooldown de notificación de 24h, usando la misma clasificación de signature por familia (`io_<disk>_ata_connection_error`, `io_<disk>_block_io_error`, `io_<disk>_ata_failed_command`) que el escaneo periódico. Ambos caminos deduplican ahora en la misma fila vía el UPSERT en `record_disk_observation`, de modo que los conteos de ocurrencias son precisos sin importar qué detector disparó primero.

---

## 🔧 Pulido del instalador NVIDIA

### Race condition de `lsmod` silenciada
Durante la reinstalación, la verificación de unload de módulos en `unload_nvidia_modules` producía errores espurios `lsmod: ERROR: could not open '/sys/module/nvidia_uvm/holders'` porque `lsmod` lee `/proc/modules` y luego abre el directorio `holders/` de cada módulo, que desaparece transitoriamente mientras el módulo está siendo eliminado. La comprobación lee ahora `/proc/modules` directamente e inserta sleeps cortos para dejar que el kernel finalice el unload antes de re-verificar. Aplicado en el mismo espíritu a los otros cuatro call sites de `lsmod` en el script.

### Dialog → whiptail en el flujo de update LXC
El mensaje "Insufficient Disk Space" en `update_lxc_nvidia` y la confirmación "Update NVIDIA in LXC Containers" usan ahora dialogs estilo `whiptail` consistentes con el resto del messaging in-flow, evitando la rotura visual que `dialog --msgbox` causaba al renderizarse en mitad de la secuencia en la fase de update de contenedores.

---

## 🧵 Helper de ciclo de vida LXC — Stop seguro con timeout

Un `pct stop` simple puede colgarse indefinidamente cuando el contenedor tiene un lock obsoleto de una operación abortada previa, cuando los procesos de dentro (Plex, Jellyfin, bases de datos) ignoran TERM y caen en uninterruptible-sleep mientras la GPU que estaban usando es arrancada, o cuando `pct shutdown --timeout` no es respetado por pct mismo. Reportes de campo de esperas de 5+ min durante mode switches de GPU hicieron de esto un peligro real de UX.

Nuevo helper compartido `_pmx_stop_lxc <ctid> [log_file]` en `pci_passthrough_helpers.sh`:
1. Devuelve 0 inmediatamente si el contenedor no está corriendo
2. `pct unlock` best-effort (silencioso ante fallo) — la mayoría de contenedores no están realmente bloqueados; solo nos importan los casos en que lo están
3. `pct shutdown --forceStop 1 --timeout 30` envuelto en un `timeout 45` externo para no esperar nunca más que eso a la fase graceful, incluso si pct se atasca en I/O del backend
4. Verifica el estado real vía `pct status` — pct puede devolver no-cero mientras el contenedor está de hecho parado
5. Si sigue corriendo, `pct stop` envuelto en `timeout 60`. Verificar de nuevo
6. Devuelve 1 solo si el contenedor está realmente atascado tras ~107 s totales — el wizard continúa en lugar de colgarse

Cableado en las tres rutas de modo GPU que paran LXCs durante un switch: `switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh`, y `add_gpu_vm.sh::cleanup_lxc_configs`.

---

## ⚙️ Estabilidad del prompt de reboot en `add_gpu_vm.sh`

El prompt final "Reboot Required" del wizard de asignación GPU-a-VM estaba disparando reboots espurios en ciertas invocaciones de cadena de menú (`menu` → `main_menu` → `hw_grafics_menu` → `add_gpu_vm`). Con el helper `_pmx_yesno` a veces devolvía exit 0 sin que el usuario hubiera confirmado realmente, llamando `reboot` de inmediato. Con un `read` simple en su lugar el proceso quedaba suspendido por SIGTTIN cuando la cadena de menú desligaba el script del grupo de proceso foreground del terminal, dejando `[N]+ Stopped menu` en el shell padre sin posibilidad de responder.

El prompt usa ahora `whiptail --yesno` invocado directamente (el patrón verificado para funcionar de forma fiable en esa cadena de menú) e inserta una pausa `Press Enter to continue ... read -r` entre la respuesta "Yes" y la llamada real a `reboot` — de modo que un Enter accidental en el botón de confirmar no puede disparar un reboot inmediato sin un paso de confirmación visible primero.

---

### 🙏 Gracias

Gracias a los usuarios que reportaron los casos de SR-IOV, LiteLLM/MLX y GPU + audio — estas mejoras existen gracias a reportes detallados y reproducibles. No dudéis en seguir reportando issues o sugiriendo mejoras 🙌.

---


## 2026-04-17

### Nueva versión ProxMenux v1.2.0 — *AI-Enhanced Monitoring*


![ProxMenux AI](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_ai.png)

Esta release es la culminación del ciclo beta v1.1.9.1 → v1.1.9.6 e introduce la mayor evolución de **ProxMenux Monitor** hasta la fecha: notificaciones mejoradas con IA, un sistema de notificaciones multicanal rediseñado, una experiencia de hardware y almacenamiento totalmente reelaborada, y mejoras amplias de rendimiento en todo el stack de monitorización. También consolida todo el trabajo reciente en los scripts de Storage, Hardware y GPU/TPU.

---

## 🤖 ProxMenux Monitor — Notificaciones mejoradas con IA

Las notificaciones pueden mejorarse ahora usando IA para generar mensajes claros y contextuales en lugar del output técnico crudo.

Ejemplo — en lugar de `backup completed exitcode=0 size=2.3GB`, la IA produce: *"The web server backup completed successfully. Size: 2.3GB"*.

### Lo que hace la IA
- Transforma notificaciones técnicas en mensajes legibles
- Traduce a tu idioma preferido
- Te deja elegir el nivel de detalle: minimal, standard o detailed
- Funciona con Telegram, Discord, Email, Pushover y Webhooks

### Lo que la IA NO hace
- **No** es un chatbot ni un asistente
- **No** analiza tu sistema ni toma decisiones
- **No** tiene acceso a datos más allá de la notificación que está procesando
- **No** ejecuta comandos ni modifica el servidor
- **No** almacena historial ni aprende de tus datos

### Soporte multi-proveedor
Elige entre 6 proveedores de IA, cada uno con su propia API key almacenada de forma independiente:
- **Groq** — inferencia rápida, free tier generoso
- **Google Gemini** — excelente relación calidad/precio, free tier disponible
- **OpenAI** — estándar de la industria
- **Anthropic Claude** — excelente para escritura y traducción
- **OpenRouter** — 300+ modelos con una sola API key
- **Ollama** — ejecución 100% local, sin internet

### Verified AI Models
Una lista curada de modelos (`verified_ai_models.json`) testeada específicamente para mejora de notificaciones.

- **Verificación híbrida**: el sistema obtiene los modelos del lado del proveedor y filtra para mostrar solo los testeados que funcionan correctamente
- **Memoria de modelo por proveedor**: el modelo seleccionado se guarda por proveedor, de modo que cambiar de proveedor preserva cada elección
- **Verificación diaria**: una tarea en background comprueba la disponibilidad de modelos y migra automáticamente a una alternativa verificada si el modelo actual desaparece
- **Modelos incompatibles excluidos**: Whisper, TTS, image/video, embeddings, guard models, etc. se filtran por proveedor

| Provider | Recommended | Also Verified |
|----------|-------------|---------------|
| Gemini | gemini-2.5-flash-lite | gemini-flash-lite-latest |
| OpenAI | gpt-4o-mini | gpt-4.1-mini |
| Groq | llama-3.3-70b-versatile | llama-3.1-70b-versatile, llama-3.1-8b-instant, llama3-70b-8192, llama3-8b-8192, mixtral-8x7b-32768, gemma2-9b-it |
| Anthropic | claude-3-5-haiku-latest | claude-3-5-sonnet-latest, claude-3-opus-latest |
| OpenRouter | meta-llama/llama-3.3-70b-instruct | meta-llama/llama-3.1-70b-instruct, anthropic/claude-3.5-haiku, google/gemini-flash-2.5-flash-lite, openai/gpt-4o-mini, mistralai/mixtral-8x7b-instruct |
| Ollama | (todos los modelos locales) | Sin filtrado — muestra todos los modelos instalados |

### Custom AI Prompts
Los usuarios avanzados pueden definir su propio prompt para tener control total sobre el formato y la traducción.

- **Selector de Prompt Mode** — Default Prompt o Custom Prompt
- **Export / Import** — guarda y comparte prompts custom entre instalaciones
- **Example Template** — punto de partida para construir tu propio prompt
- **Community Prompts** — enlace directo a GitHub Discussions para compartir plantillas
- El selector de idioma se oculta en modo Custom Prompt (defines el idioma de salida en el propio prompt)

### Contexto enriquecido
- El **uptime** del sistema se incluye solo para eventos de error/warning (no informativos) — ayuda a distinguir errores de arranque vs runtime
- Tracking de **frecuencia de eventos** — indica problemas recurrentes vs puntuales
- Datos de **SMART disk health** pasados para errores relacionados con discos
- La base de datos de **errores conocidos de Proxmox** mejora la precisión del diagnóstico
- Instrucciones de prompt más claras para prevenir alucinaciones de la IA

---

## 📨 Rediseño del sistema de notificaciones

- **Arquitectura multicanal** — canales Telegram, Discord, Pushover, Email y Webhook corriendo simultáneamente
- **Configuración por evento** — habilita/deshabilita tipos de evento específicos por canal
- **Channel Overrides** — personaliza el comportamiento de notificación por canal
- **Endpoint webhook seguro** — sistemas externos pueden enviar notificaciones autenticadas
- **Almacenamiento cifrado** — API keys y datos sensibles guardados cifrados
- **Procesamiento basado en cola** — worker en background con reintento automático para notificaciones fallidas
- **Almacenamiento de config basado en SQLite** — reemplaza el config basado en ficheros para mayor fiabilidad

### Soporte de Telegram Topics
Envía notificaciones a un topic específico dentro de grupos con Topics habilitado.
- Nuevo campo **Topic ID** en el canal Telegram
- Detección automática de grupos con topics habilitados
- Totalmente retrocompatible

### Notificaciones de update de ProxMenux
El Monitor detecta ahora cuándo se publica una nueva versión de ProxMenux.
- **Doble canal** — monitoriza tanto stable (`version.txt`) como beta (`beta_version.txt`)
- **Integración con GitHub** — compara versiones locales vs remotas
- **Dashboard Update Indicator** — el logo de ProxMenux cambia a una variante de update cuando se detecta una nueva versión (no intrusivo, sin popups)
- **Estado persistente** — el estado se guarda en `config.json`, reseteado por los scripts de update
- Un único toggle en Settings controla ambos canales (habilitado por defecto)

---

## 🖥️ Panel de Hardware — Detección ampliada

La página Hardware se ha ampliado significativamente, con mejor detección y detalle por dispositivo más rico.

- **Controladoras SCSI / SAS / RAID** — modelo, driver y slot PCI mostrados en la sección de storage controllers
- **Detección de PCIe Link Speed** — los drives NVMe muestran la velocidad de link actual (generación PCIe y ancho de carriles), facilitando detectar drives que rinden por debajo por ancho de banda limitado del slot
- **Modal de detalle de disco mejorado** — los drives NVMe, SATA, SAS y USB exponen ahora sus campos específicos (info de link PCIe, versión/velocidad SAS, tipo de interfaz) en lugar de una vista genérica
- **Reconocimiento más inteligente de tipo de disco** — etiquetado uniforme para NVMe SSDs, SATA SSDs, HDDs y discos extraíbles
- **Caching de Hardware Info** (`lspci`, `lspci -vmm`) — la caché de 5 min evita escaneos repetidos de datos que no cambian

---

## 💽 Storage Overview — Salud, observaciones, exclusiones

El Storage Overview se ha reelaborado en torno al estado en tiempo real y al tracking controlado por el usuario.

### Alineación del estado de salud de disco
- Los badges reflejan ahora el estado **actual** SMART reportado por Proxmox, no un peor histórico
- **Observaciones preservadas** — los hallazgos históricos siguen accesibles vía el badge "X obs."
- **Recuperación automática** — cuando SMART reporta healthy de nuevo, el disco muestra inmediatamente **Healthy**
- Eliminado el viejo tracking `worst_health` que requería limpieza manual

### Mejoras del registro de discos
- **Lookup inteligente por serial** — cuando un serial es desconocido el sistema comprueba si existe una entrada con serial antes de insertar una nueva
- **Sin duplicados** — previene entradas separadas para el mismo disco apareciendo con/sin serial
- **Soporte de discos USB** — gestiona drives USB que pueden aparecer bajo nombres de dispositivo distintos entre reboots

### Exclusiones de Storage e interfaces de Red
- Sección **Storage Exclusions** — excluye drives de la monitorización de salud y notificaciones
- **Network Interface Exclusions** — nueva sección para excluir interfaces (bridges `vmbr`, bonds, NICs físicas, VLANs) de salud y notificaciones; ideal para interfaces deshabilitadas intencionadamente que de otro modo generarían falsas alertas
- **Toggles separados** por ítem para Health monitoring y Notifications

### Robustez en la detección de discos
- **Validación de Power-On-Hours** — detecta y corrige valores absurdamente grandes (miles de millones de horas) en drives con codificación SMART no estándar
- **Bit masking inteligente** — extrae el valor correcto de drives que empaquetan info extra en bytes altos
- **Fallback elegante** — muestra "N/A" en lugar de números imposibles cuando los datos no pueden parsearse

---

## 🧠 Monitor de salud y ciclo de vida de errores

### Limpieza de errores obsoletos
Los errores de recursos que ya no existen se resuelven ahora automáticamente.
- **VMs / CTs eliminadas** — los errores relacionados se auto-resuelven cuando se elimina el recurso
- **Discos retirados** — los errores de drives USB desconectados o hot-swap se limpian
- **Cambios de cluster** — los errores de cluster se limpian cuando un nodo abandona el cluster
- **Patrones de log** — los errores basados en logs se auto-resuelven tras 48 horas sin recurrencia
- **Updates de seguridad** — las notificaciones de update se auto-resuelven tras 7 días

### Sistema de migración de base de datos
- **Detección automática de columnas** — las columnas faltantes se añaden en el arranque
- **Compatibilidad de schema** — funciona tanto con convenciones de nombrado de columna antiguas como nuevas
- **Retrocompatible** — se soportan bases de datos de versiones anteriores de ProxMenux
- **Migración elegante** — sin pérdida de datos durante updates de schema

---

## 🧩 Modal de detalle VM / CT

El modal de detalle VM/CT se ha rediseñado por completo para mejorar la usabilidad.

- **Navegación con tabs** — *Overview* (información general, estado, uso de recursos) y *Backups* (historial dedicado)
- **Mejoras visuales** — iconos en todo, jerarquía y espaciado mejorados, mejor distinción VM vs CT
- **Adaptación a móvil** — se adapta correctamente a pantallas móviles tanto en webapp como en acceso directo por navegador, sin más overflow en dispositivos pequeños
- **Controles touch-friendly** — botones y espaciado mayores

### Modal de Secure Gateway
- **Lista de storage con scroll** cuando hay muchos destinos disponibles
- Layout adaptado a móvil y jerarquía visual mejorada

### Conexión de terminal
- **Fix de bucle de reconexión** que afectaba a dispositivos móviles
- Manejo mejorado de WebSocket para navegadores móviles
- Recuperación más elegante de timeouts de conexión

### Gestión de Fail2ban y Lynis
- **Botones de delete** añadidos en Settings para ambas herramientas
- Eliminación limpia de paquetes y ficheros de configuración
- Dialog de confirmación para prevenir borrado accidental

---

## ⚡ Optimizaciones de rendimiento

Reducción importante de uso de CPU y eliminación de picos en el Monitor.

### Intervalos de polling escalonados
Los collectors corren ahora en schedules con offset para prevenir ejecución simultánea:

| Collector | Schedule |
|-----------|----------|
| CPU sampling | Cada 30s en offset 0 |
| Temperature sampling | Cada 15s en offset 7s |
| Latency pings | Cada 60s en offset 25s |
| Temperature record | Cada 60s en offset 40s |
| Health collector | Arranca en offset 55s |
| Notification polling | Health=10s, Updates=30s, ProxMenux=45s, AI=50s |

### Información de sistema cacheada
Los comandos costosos se cachean ahora para reducir ejecución repetida:

| Command | Cache TTL | Impact |
|---------|-----------|--------|
| `pveversion` | 6 horas | Elimina picos de CPU del 23%+ por ejecución de Perl |
| `apt list --upgradable` | 6 horas | Reduce consultas del gestor de paquetes |
| `pvesh get /cluster/resources` | 30 segundos | 6 llamadas API por request reducidas a 1 |
| `sensors` | 10 segundos | Lecturas de temperatura cacheadas entre polls |
| `smartctl` (SMART health) | 30 minutos | Health checks de disco reducidos desde cada 5 min |
| `lspci` / `lspci -vmm` | 5 minutos | Info de hardware cacheada (no cambia) |
| `journalctl --since 24h` | 1 hora | Conteo de intentos de login cacheado (92% de reducción) |

### Timeouts de journalctl aumentados
Previene cascadas de timeout bajo carga del sistema:

| Query Type | Before | After |
|------------|--------|-------|
| Short-term (3-10 min) | 3s | 10s |
| Medium-term (1 hour) | 5s | 15s |
| Long-term (24 hours) | 5s | 20s |

### Frecuencia de polling reducida
- Intervalo de `TaskWatcher` subido de **2s → 5s** (60% menos comprobaciones)

### GitHub Actions
- Todas las actions de workflow actualizadas a **v6** para compatibilidad con Node.js 24
- Warnings de deprecación eliminados en CI/CD

---

## 🧰 Scripts — Trabajo en Storage, Hardware y GPU/TPU

Esta release también consolida trabajo significativo en los scripts core de ProxMenux.

### Scripts de Storage
- **Tests SMART programados** y flujo interactivo de test SMART mejorado con feedback de progreso más claro
- Reelaboración de **formateo de disco** (`format-disk.sh`) con selección de dispositivo más segura y flujo de dialog
- **Disk passthrough** para VMs y CTs — enumeración de dispositivos actualizada, identificación basada en serial, y teardown más limpio
- **Adición de controladora NVMe para VMs** — selección de tipo de controladora y detección de slot mejoradas
- **Import disk image** — validación de path más suave y reporte de progreso
- Refresh de la guía manual de **Disk & storage**

### Scripts de Hardware / GPU / TPU
- **Coral TPU installer** actualizado para kernels y udev rules actuales (Proxmox VE 8 & VE 9)
- **NVIDIA installer** — instalación de driver más limpia, manejo de kernel headers, y flujo de attachment VM/LXC
- **GPU mode switch** (variantes directa e interactiva) — switching más seguro entre modos iGPU
- **Add GPU to VM / LXC** — dialogs de selección unificados y gestión de permisos
- **Herramientas de GPU Intel / AMD** mantenidas en sync con los nuevos patrones compartidos
- **Hardware & graphics menu** reestructurado para consistencia con el resto de ProxMenux


## 2026-03-14

### Nueva versión v1.1.9 — *Helper Scripts Catalog Rebuilt*

### Cambiado

- **Helper Scripts Menu — Reconstrucción completa del catálogo**
  El catálogo de Helper Scripts se ha reconstruido por completo para adaptarse a la nueva arquitectura de datos del proyecto [Community Scripts](https://community-scripts.github.io/ProxmoxVE/).

  La implementación previa dependía de un fichero `metadata.json` que ya no existe en el repositorio upstream. El catálogo conecta ahora directamente a la **API de PocketBase** (`db.community-scripts.org`), que es la nueva fuente de datos oficial del proyecto.

  Un nuevo workflow de GitHub Actions genera un índice local `helpers_cache.json` que reemplaza la antigua dependencia de metadata. Esta nueva caché es más rica, más estructurada, e incluye:
  - Tipo de script, slug, descripción, notas y credenciales por defecto
  - Variantes de OS por script (p. ej. Debian, Alpine) — cada una mostrada como una opción seleccionable separada en el menú
  - URL directa de GitHub y **URL Mirror** (`git.community-scripts.org`) para cada script
  - Nombres de categoría embebidos directamente en la caché — sin necesidad de requests externos para construir el menú
  - Metadata adicional: puerto por defecto, website, logo, soporte de update, disponibilidad ARM

  Los scripts que soportan múltiples variantes de OS (p. ej. Docker con Alpine y Debian) muestran ahora correctamente **una entrada por OS**, cada una con su propia opción de descarga GitHub y Mirror — restaurando el comportamiento que existía antes de la migración upstream.

---

### 🎖 Reconocimiento especial

Esta actualización no habría sido posible sin la apertura y colaboración de los mantenedores de **Community Scripts**.

Cuando la estructura de metadata upstream cambió y rompió el catálogo de ProxMenux, los mantenedores respondieron rápidamente, explicaron la nueva arquitectura en detalle y proporcionaron toda la información necesaria para reconstruir la integración limpiamente.

Agradecimientos especiales a:

- **MickLeskCanbiZ ([@MickLesk](https://github.com/MickLesk))** — por documentar la nueva estructura de path de scripts por tipo y slug, y por la guía técnica clara y directa.
- **Michel Roegl-Brunner ([@michelroegl-brunner](https://github.com/michelroegl-brunner))** — por explicar la nueva estructura de colecciones de PocketBase (`script_scripts`, `script_categories`).

El proyecto Helper Scripts es un recurso extraordinario para la comunidad Proxmox. Los scripts pertenecen enteramente a sus autores y mantenedores — ProxMenux simplemente ofrece una forma guiada de descubrirlos y lanzarlos. Todo el crédito va a la comunidad detrás de [community-scripts/ProxmoxVE](https://github.com/community-scripts/ProxmoxVE).

## 2025-09-18

### Nueva versión v1.1.8 — *ProxMenux Offline Mode*

![ProxMenux Offline](https://macrimi.github.io/ProxMenux/ProxMenux_offline.png)

---

### Añadido

- **Modo de ejecución offline (sin dependencia de GitHub)**  
  Todos los scripts core de ProxMenux se ejecutan ahora **enteramente en local**, sin requerir requests en vivo a GitHub (`raw.githubusercontent.com`).  
  Este cambio proporciona:
  - Mayor estabilidad durante la ejecución
  - Sin interrupciones por timeouts de red o bloqueos regionales de GitHub
  - Soporte para **entornos offline o aislados**

  ⚠️ Esta actualización resuelve issues recientes donde usuarios en ciertas regiones eran incapaces de ejecutar scripts debido a errores de CDN o filtrado TLS al descargar ficheros `.sh` desde URLs raw de GitHub.

  **🎖 Reconocimiento especial: @cod378**  
  Esta conversión offline ha sido posible gracias al extraordinario trabajo de **@cod378**,  
  que rediseñó toda la lógica interna del installer y el updater, refactorizó el sistema de gestión de ficheros,  
  e implementó el nuevo workflow de ejecución totalmente local.  
  Sin su colaboración, dedicación y aportación técnica, esta transformación no habría sido posible.

- **ProxMenux Monitor v1.0.1**  
  Esta actualización trae un gran salto en la interfaz de **ProxMenux Monitor**.  
  Nuevas funciones y mejoras:
  - `Proxy Support`: Accede a ProxMenux a través de proxies inversos con plena funcionalidad
  - `Authentication System`: Asegura tu dashboard con protección por contraseña
  - `Two-Factor Authentication (2FA)`: Soporte opcional TOTP para mayor seguridad
  - `PCIe Link Speed Detection`: Ver velocidades de conexión NVMe y detectar cuellos de botella de rendimiento
  - `Enhanced Storage Display`: Auto-formatea tamaños de disco (GB → TB cuando corresponde)
  - `SATA/SAS Interface Info`: Detecta y muestra el tipo de storage (SATA, SAS, NVMe, etc.)
  - `Health Monitoring System`: Health check integrado del sistema con alertas descartables
  - Renderizado mejorado entre navegadores y mejor rendimiento

- **Helper Scripts Menu (Mirror Support)**  
  El menú `Helper Scripts` ahora:
  - Detecta **URLs mirror** y muestra opciones de descarga alternativas cuando están disponibles
  - Lista las versiones de OS disponibles cuando un helper script depende de la versión (p. ej. instaladores de plantillas)

---

### Arreglado

- Fixes menores y refinamientos a lo largo del codebase para asegurar compatibilidad offline total y una experiencia de usuario más suave.



## 2025-09-04

### Nueva versión v1.1.7

### Añadido

- **ProxMenux Monitor**  
  Tu nueva herramienta de monitorización para Proxmox. Descubre todas las funciones que te ayudarán a gestionar y supervisar tu infraestructura eficientemente.

  ProxMenux Monitor está diseñado para soportar futuras actualizaciones donde **se puedan disparar acciones sin usar el terminal**, gestionadas a través de una **interfaz amigable** accesible en múltiples formatos y dispositivos.

  Accede en: **http://your-server-ip:8008**

  ![ProxMenux Monitor](https://macrimi.github.io/ProxMenux/monitor/welcome.png)
- **Nuevo método de eliminación de banner**  
  Una nueva función para deshabilitar el mensaje de suscripción de Proxmox con seguridad mejorada:
  - Crea un backup completo antes de modificar ningún fichero
  - Muestra un warning claro de que pueden producirse breaking changes con futuras actualizaciones de la GUI
  - Si la GUI no carga, el usuario puede revertir los cambios por SSH desde el menú post-install usando la herramienta **"Uninstall Options → Restore Banner"**

  Gracias especiales a **@eryonki** por proporcionar el método mejorado.

---

### Mejorado

- **CORAL TPU Installer actualizado para PVE 9**  
  El instalador del driver CORAL TPU soporta ahora tanto **Proxmox VE 8 como VE 9**, asegurando compatibilidad con los kernels y udev rules más recientes.

- **Instalación e integración de Log2RAM**  
  - La instalación de Log2RAM es ahora idempotente y puede ejecutarse con seguridad múltiples veces.
  - Ajusta automáticamente la configuración de `journald` para alinearse con el tamaño y comportamiento de Log2RAM.
  - Asegura que el journaling esté correctamente afinado para evitar overflows o agotamiento de RAM en sistemas con poca memoria.

- **Función de optimización de Red (LXC + NFS)**  
  Mejorada para prevenir warnings de "martian source" en setups donde **contenedores LXC comparten storage con VMs** vía NFS dentro del mismo servidor.

- **Progreso de APT Upgrade**  
  Al ejecutar actualizaciones completas del sistema vía ProxMenux, se muestra ahora una **barra de progreso en tiempo real**, dando al usuario visibilidad clara del proceso de update.

---

### Arreglado

- Otras pequeñas mejoras y fixes para optimizar el rendimiento en runtime y eliminar bugs menores.



## 2025-01-10

### Nueva versión v1.1.6

![Shared Resources Menu](https://macrimi.github.io/ProxMenux/share/storage-share-menu.png)


### Añadido

- **Nuevo menú: Mount and Share Manager**  
  Introducido un nuevo menú integral para gestionar recursos compartidos entre el host Proxmox y los contenedores LXC:

  **Opciones de configuración del host:**
  - **Configure NFS Shared on Host** - Añadir, ver y eliminar recursos NFS compartidos en el servidor Proxmox con gestión automática de exports
  - **Configure Samba Shared on Host** - Añadir, ver y eliminar recursos Samba/CIFS compartidos en el servidor Proxmox con configuración de share
  - **Configure Local Shared on Host** - Crear y gestionar directorios locales compartidos con los permisos adecuados en el host Proxmox

  **Opciones de integración LXC:**
  - **Configure LXC Mount Points (Host ↔ Container)** - **Función core** que permite montar directorios del host dentro de contenedores LXC con gestión automática de permisos. Incluye la capacidad de **ver los mount points existentes** para cada contenedor de forma clara y organizada y **eliminar mount points** con verificación apropiada de que el proceso se completó con éxito. Especialmente optimizado para **contenedores no privilegiados** donde el mapeo UID/GID es crítico.
  - **Configure NFS Client in LXC** - Configura un cliente NFS dentro de contenedores privilegiados
  - **Configure Samba Client in LXC** - Configura un cliente Samba dentro de contenedores privilegiados
  - **Configure NFS Server in LXC** - Instala servidor NFS dentro de contenedores privilegiados
  - **Configure Samba Server in LXC** - Instala servidor Samba dentro de contenedores privilegiados

  **Documentación y soporte:**
  - **Help & Info (commands)** - Guías integrales con instrucciones manuales paso a paso para todos los escenarios de compartición

  Todo el sistema está construido en torno a la funcionalidad de **LXC Mount Points**, que detecta automáticamente los tipos de filesystem, gestiona el mapeo de permisos entre usuarios del host y del contenedor, y proporciona integración fluida tanto para contenedores privilegiados como no privilegiados.

---

### Mejorado

- **Mejora de auto-detección de Log2RAM**  
  En el script automático de post-install, la función de instalación de Log2RAM ahora pregunta al usuario cuando la detección automática de disco ssd/m2 falla.
  Esto asegura que Log2RAM pueda instalarse aún en sistemas donde la detección automática de disco no funciona correctamente.

---

### Arreglado

- **Verificación del repositorio de updates de Proxmox**  
  Arreglado un issue en la función de update de Proxmox donde los ficheros source vacíos del repositorio causaban errores durante la verificación de conflictos. La función gestiona ahora correctamente ficheros vacíos de `/etc/apt/sources.list.d/` sin lanzar falsos warnings.

  Gracias a **@JF_Car** por reportar este issue.

---

### Reconocimientos

Gracias especiales a **@JF_Car**, **@ghosthvj** y **@jonatanc** por sus pruebas, feedback valioso y sugerencias que ayudaron a refinar la funcionalidad de recursos compartidos y a mejorar la experiencia general de usuario.



## 2025-08-20

### Nueva versión v1.1.5

### Añadido

- **Nuevo script: Upgrade PVE 8 a PVE 9**  
  Añadida una herramienta de upgrade completa ubicada bajo `Utilities and Tools`. Proporciona:
  1. **Upgrade automático** de PVE 8 a 9
  2. **Upgrade interactivo** con confirmaciones paso a paso
  3. **Modo check-only** usando `check-pve8to9`
  4. **Instrucciones manuales** mostradas en orden para usuarios que prefieren actualizar manualmente

- **Nuevas herramientas en System Utilities**
  - [`s-tui`](https://github.com/amanusk/s-tui): Monitorización de CPU basada en terminal con gráficas
  - [`intel-gpu-tools`](https://gitlab.freedesktop.org/drm/igt-gpu-tools): Útil para diagnósticos de GPU Intel

---

### Mejorado

- **Gestión de APT Upgrade**  
  La función de upgrade de PVE bloquea ahora el proceso si algún paquete pide confirmación manual. Esto evita upgrades parciales y asegura consistencia.

- **Optimización de Red (sysctl)**  
  - Parámetros de kernel obsoletos eliminados (p. ej. `tcp_tw_recycle`, `nf_conntrack_helper`) para prevenir warnings en **Proxmox 9 / kernel 6.14**
  - Ahora genera solo parámetros sysctl válidos y al día

- **Gestión de Patch de CPU AMD**  
  - Aplica ahora `idle=nomwait` correcto y opciones KVM (`ignore_msrs=1`, `report_ignored_msrs=0`)
  - El warning esperado está ahora documentado y gestionado con seguridad para estabilidad con Ryzen/EPYC

- **Fixes de Timezone y NTP**  
  - Detecta automáticamente la timezone usando geolocalización por IP pública
  - Fallback a UTC si la detección falla
  - Reinicia Postfix tras establecer la timezone → resuelve el warning de mismatch `/var/spool/postfix/etc/localtime`

- **Lógica del Repository & Package Installer**  
  - Verifica ahora que existan repositorios funcionales antes de instalar ningún paquete
  - Si no hay ninguno disponible, añade un repositorio **Debian stable** como fallback
  - Reemplaza el obsoleto `mlocate` por `plocate` (compatible con Debian 13 y Proxmox 9)

- **Logs y Feedback de usuario mejorados**  
  - Las acciones que fallan proporcionan ahora mensajes precisos (en lugar de marcarse falsamente como éxito)
  - Ayuda a los usuarios a entender claramente qué se ha aplicado o saltado



## 2025-08-06

### Nueva versión v1.1.4

### Añadido

- **Preparación de compatibilidad con Proxmox 9**  
  Esta versión prepara **ProxMenux** para el próximo **Proxmox VE 9**:
  - La función para añadir los repositorios oficiales de Proxmox soporta ahora el nuevo formato `.sources` usado en Proxmox 9, manteniendo retrocompatibilidad con Proxmox 8.
  - La eliminación de banner se soporta ahora opcionalmente para Proxmox 9.

- **Detección de xshok-proxmox**  
  Añadida una comprobación para detectar si el script post-install `xshok-proxmox` ya ha sido ejecutado.  
  Si se detecta, se muestra un warning para evitar ajustes conflictivos:

  ```
  It appears that you have already executed the xshok-proxmox post-install script on this system.

  If you continue, some adjustments may be duplicated or conflict with those already made by xshok.

  Do you want to continue anyway?
  ```

---

### Mejorado

- **Eliminación de banner (Proxmox 8.4.9+)**  
  Actualizada la lógica para eliminar el banner de suscripción en **Proxmox 8.4.9**, debido a cambios en `proxmoxlib.js`.

- **LXC Disk Passthrough (UUID persistente)**  
  La función para añadir un disco físico a un contenedor LXC usa ahora **paths persistentes basados en UUID**.  
  Esto asegura que los discos permanezcan correctamente montados, incluso si el orden `/dev/sdX` cambia por hardware nuevo.

  ```bash
  PERSISTENT_DISK=$(get_persistent_path "$DISK")
  if [[ "$PERSISTENT_DISK" != "$DISK" ]] ...
  ```

- **System Utilities Installer**  
  Comprueba ahora si las sources APT están disponibles antes de instalar las herramientas seleccionadas.  
  Si una nueva instalación de Proxmox no tiene repos activos, **añadirá automáticamente las sources por defecto** para evitar fallos de instalación.

- **Activación de IOMMU en sistemas ZFS**  
  La función que habilita IOMMU para passthrough verifica ahora los parámetros de kernel existentes para evitar duplicación si el usuario ya los ha configurado manualmente.

---

### Arreglado

- Limpieza de código menor y rendimiento de runtime mejorado en varios módulos.



## 2025-07-20

### Cambiado

- **Eliminación del banner de suscripción (Proxmox 8.4.5+)**  
  Mejorada la función `remove_subscription_banner` para asegurar compatibilidad con Proxmox 8.4.5, donde el método de eliminación de banner fallaba tras instalaciones limpias.

- **Detección de Log2RAM mejorada**  
  Tanto en los scripts post-install automático como personalizable, se ha mejorado la lógica para la instalación de Log2RAM.  
  Ahora detecta correctamente si Log2RAM ya está configurado y evita disparar errores o reconfiguración.

- **Instalación de Figurine optimizada**  
  La función `install_figurine` evita ahora duplicar entradas en `.bashrc` si la personalización del prompt root ya existe.


### Añadido

- **Nueva función: Nombrado persistente de interfaces de Red**  
  Añadida una nueva función `setup_persistent_network` para crear nombres de interfaz de red estables usando ficheros `.link` basados en direcciones MAC.  
  Esto evita renombrados impredecibles (p. ej. `enp2s0` convirtiéndose en `enp3s0`) cuando cambia el hardware, se reordena la topología PCI o se aplican configuraciones de passthrough.

  **¿Por qué usar ficheros `.link`?**  
  Porque los nombres predecibles de interfaz en `systemd` pueden cambiar con reordenamientos o reemplazos de hardware. Usar ficheros `.link` estáticos atados a direcciones MAC asegura consistencia, especialmente en sistemas con múltiples NICs o setups de passthrough.

  Gracias especiales a [@Andres_Eduardo_Rojas_Moya] por contribuir la función de nombrado  
  de red persistente y por la idea original.

```bash
[Match]
MACAddress=XX:XX:XX:XX:XX:XX

[Link]
Name=eth0
```


## 2025-07-01

### Nueva versión v1.1.3

![Installer Menu](https://macrimi.github.io/ProxMenux/install/install.png)

- **Dos modos de instalación para ProxMenux**  
  El installer ofrece ahora dos modos distintos:  
  1. **Versión Lite (sin traducciones):** Solo instala dos paquetes oficiales de Debian (`dialog`, `jq`) para habilitar menús y parsing JSON. No se escriben ficheros más allá del directorio de configuración.  
  2. **Versión Full (con traducciones):** Usa un virtual environment y permite seleccionar el idioma de interfaz durante la instalación.  

  Al actualizar, si el usuario cambia de full a lite, la versión vieja se **eliminará automáticamente** para una transición limpia.

### Añadido

- **Nuevo script: Setup automatizado de post-instalación**  
  Un nuevo script post-install minimal que realiza el setup esencial automáticamente:  
  - Upgrade y sync del sistema  
  - Eliminar el banner enterprise  
  - Optimizar APT, journald, logrotate, límites del sistema  
  - Mejorar gestión de kernel panic, ajustes de memoria, entropía, red  
  - Añadir tweaks a `.bashrc` y **auto-instalación de Log2RAM** (si se detecta SSD/M.2)

- **Nueva función: Configuración de Log2RAM**  
  Disponible ahora tanto en los scripts post-install personalizable como automático.  
  En sistemas con SSD/NVMe, Log2RAM se **habilita automáticamente** para preservar la vida del disco.

- **Nuevos menús:**
  - 🧰 **System Utilities Menu**  
    Permite a los usuarios seleccionar e instalar herramientas CLI útiles con validación de comando apropiada.
  - 🌐 **Network Configuration & Repair**  
    Un nuevo menú interactivo para analizar y reparar interfaces de red.

### Mejorado

- **Lógica del menú Post-Install**  
  Las opciones están ahora agrupadas más lógicamente para mejor usabilidad.

- **Menú VM Creation**  
  Mejorado con soporte mejorado de modelo de CPU y opciones custom.

- **Script UUP Dump ISO Creator**  
  - Añadida opción para **personalizar la ubicación de la carpeta temporal**  
  - Arreglado un issue donde se eliminaba la carpeta temp entera en lugar de solo el contenido  
    💡 Sugerido por [@igrokit](https://github.com/igrokit)  
    [#17](https://github.com/MacRimi/ProxMenux/issues/17), [#11](https://github.com/MacRimi/ProxMenux/issues/11)

- **Script Physical Disk to LXC**  
  Gestiona ahora **discos formateados con XFS** correctamente.  
  ¡Gracias a [@antroxin](https://github.com/antroxin) por reportar y testear!

- **System Utilities Installer**  
  Reescrito para **verificar la disponibilidad del comando** tras la instalación, asegurando que las herramientas funcionen como se espera.  
  🐛 Fix para [#18](https://github.com/MacRimi/ProxMenux/issues/18) por [@DST73](https://github.com/DST73)

### Arreglado

- **Habilitar IOMMU en ZFS**  
  La detección y configuración para habilitar IOMMU en sistemas basados en ZFS es ahora totalmente funcional.  
  🐛 Fix para [#15](https://github.com/MacRimi/ProxMenux/issues/15) por [@troponaut](https://github.com/troponaut)

### Otros

- Mejoras de rendimiento y limpieza de código en varios módulos.



## 2025-06-06

### Añadido

- **Nuevo menú: Proxmox PVE Helper Scripts**  
  Introducido oficialmente el nuevo menú **Proxmox PVE Helper Scripts**, reemplazando el anterior: Esenciales Proxmox.  
  Este nuevo menú incluye:
  - Búsqueda de script por nombre en tiempo real
  - Navegación basada en categoría

  Es una forma más limpia, rápida y funcional de acceder a los scripts de la comunidad en Proxmox.

  ![Helper Scripts Menu](https://macrimi.github.io/ProxMenux/menu-helpers-script.png)


- **Nuevos modelos de CPU en VM Creation**  
  El menú de selección de CPU en VM creation ha sido ampliado considerablemente para soportar perfiles avanzados de CPU QEMU y x86-64.  
  Esto permite mejor compatibilidad con sistemas guest modernos y fine-tuning del rendimiento para workloads específicos, incluyendo virtualización anidada y funciones asistidas por hardware.


  ![CPU Config](https://macrimi.github.io/ProxMenux/vm/config-cpu.png)

  Gracias a **@Nida Légé (Nidouille)** por sugerir esta mejora.


- **Soporte para imágenes de disco `.raw`**  
  La herramienta de import de disco para VMs soporta ahora ficheros `.raw`, además de `.img`, `.qcow2` y `.vmdk`.  
  Esto mejora la compatibilidad cuando se trabaja con exports de disco de otros hypervisors o herramientas de backup.

  💡 Sugerido por **@guilloking** en [GitHub Issue #5](https://github.com/MacRimi/ProxMenux/issues/5)


- **Detección de Locale al saltarse idiomas**  
  La función que deshabilita idiomas extra de APT incluye ahora:
  - Detección automática de locale (`LANG`)
  - Auto-generación de `en_US.UTF-8` si no se encuentra ninguno
  - Previene warnings durante ejecución de scripts debido a locale indefinido


### Mejorado

- **Lógica de saltado de idioma APT**  
  La gestión mejorada de locale asegura compatibilidad del sistema antes de deshabilitar traducciones:
  ```bash
  if ! locale -a | grep -qi "^${default_locale//-/_}$"; then
      echo "$default_locale UTF-8" >> /etc/locale.gen
      locale-gen "$default_locale"
  fi
  ```

- **Velocidad de System Update**  
  Los upgrades de sistema post-install son ahora más rápidos:  
  - El proceso de upgrade (`dist-upgrade`) está separado de las actualizaciones de índice de plantillas de contenedor.
  - El refresh de índice es ahora una función opcional seleccionada en el script.



## 2025-05-27

### Arreglado
- **URL de ISO de Kali Linux actualizada**  
  Arreglada la URL de descarga incorrecta para el ISO de Kali Linux en el módulo de instalador Linux. El nuevo path correcto es:  
  ```
  https://cdimage.kali.org/kali-2025.1c/kali-linux-2025.1c-installer-amd64.iso
  ```

### Mejorado
- **Transiciones de menú dialog más rápidas**  
  Mejorada la respuesta UI en todos los menús interactivos reemplazando `whiptail` por `dialog`, ofreciendo transiciones más rápidas y navegación más suave.

- **Soporte Coral USB en LXC**  
  Mejorada la lógica para configurar passthrough de Coral USB TPU en contenedores LXC:
  - Refactorizada la configuración en bloques modulares con mejor estructura y comentarios inline.
  - Separación clara de la lógica de Coral USB (`/dev/coral`) y Coral M.2 (`/dev/apex_0`).
  - Mantiene retrocompatibilidad con configuraciones LXC existentes.
  - Introducido passthrough Coral USB persistente usando una udev rule:
    ```bash
    # Create udev rule for Coral USB
    SUBSYSTEM=="usb", ATTRS{idVendor}=="18d1", ATTRS{idProduct}=="9302", MODE="0666", TAG+="uaccess", SYMLINK+="coral"
    
    # Map /dev/coral if it exists
    if [ -e /dev/coral ]; then
        echo "lxc.mount.entry: /dev/coral dev/coral none bind,optional,create=file" >> "$CONFIG_FILE"
    fi
    ```
  - Gracias especiales a **@Blaspt** por validar el passthrough Coral USB persistente y por sugerir el uso del symlink `/dev/coral`.


### Añadido
- **Soporte de passthrough Coral USB persistente**  
  Añadido soporte de udev rule para dispositivos Coral USB para mapearlos persistentemente como `/dev/coral`, habilitando passthrough consistente entre reboots. Este path se detecta y mapea automáticamente en la configuración del contenedor.

- **Integración de RSS Feed**  
  Añadido soporte para generar un RSS feed para el changelog, permitiendo a los usuarios mantenerse informados de updates a través de clientes de noticias.

- **Automatización del Release Service**  
  Implementado un nuevo servicio de gestión de release para automatizar la publicación y tagging de versiones, empezando con la versión **v1.1.2**.


## 2025-05-13

### Arreglado

- **Fix de startup en versiones recientes de Proxmox**\
  Arreglado un issue donde algunas instalaciones recientes de Proxmox carecían del directorio `/usr/local/bin`, causando errores al instalar el menú de ejecución. El script crea ahora el directorio si no existe antes de descargar el menú principal.\
  Gracias a **@danielmateos** por detectar y reportar este issue.

### Mejorado

- **Lógica de instalación de Lynis actualizada en Post-Install Settings**\
  La función `install_lynis()` se ha mejorado para instalar siempre la **última versión** de Lynis clonando el repositorio oficial de GitHub:
  ```
  https://github.com/CISOfy/lynis.git
  ```
  El proceso de instalación asegura ahora que siempre se obtenga la última versión y se enlace correctamente dentro del path del sistema.

  Gracias a **@Kamunhas** por reportar esta oportunidad de mejora.

- **Optimización de memoria equilibrada para sistemas con poca memoria**  
  Mejorados los ajustes de memoria por defecto para soportar mejor sistemas con RAM limitada. La configuración previa podía impedir que servidores de bajas specs arrancaran. Ahora se usa un conjunto más equilibrado de parámetros de kernel, y la compactación de memoria se habilita si el sistema la soporta.

  ```bash
  cat <<EOF | sudo tee /etc/sysctl.d/99-memory.conf
  # Balanced Memory Optimization
  vm.swappiness = 10
  vm.dirty_ratio = 15
  vm.dirty_background_ratio = 5
  vm.overcommit_memory = 1
  vm.max_map_count = 65530
  EOF

  # Enable memory compaction if supported by the system
  if [ -f /proc/sys/vm/compaction_proactiveness ]; then
    echo "vm.compaction_proactiveness = 20" | sudo tee -a /etc/sysctl.d/99-memory.conf
  fi

  # Apply settings
  sudo sysctl -p /etc/sysctl.d/99-memory.conf
  ```

  Estos valores ayudan a mantener la capacidad de respuesta y la estabilidad del sistema incluso en condiciones de memoria constreñidas.

  Gracias a **@chesspeto** por señalar este issue y ayudar a refinar la optimización.


## 2025-05-04

### Añadido
- **Menú interactivo Help & Info**  
  Añadido un nuevo script llamado `Help and Info`, que proporciona un menú interactivo de referencia de comandos para Proxmox VE a través de una interfaz basada en dialog.  
  Esta herramienta ofrece a los usuarios una forma rápida de navegar y copiar comandos útiles para gestionar y mantener su servidor Proxmox, todo en una ubicación centralizada.

  ![Help and Info Menu](https://macrimi.github.io/ProxMenux/help/help-info-menu.png)

  *Figura 1: Menú interactivo de referencia de comandos Help and Info.*

- **Uninstaller para utilidades Post-Install**  
  Se ha añadido un nuevo script al menú **Post-instalación**, permitiendo a los usuarios desinstalar utilidades o paquetes que se instalaron previamente a través del script post-install.

### Mejorado
- **Menú de selección de utilidades en el script de Post-instalación**  
  La sección `Install Common System Utilities` incluye ahora un menú donde los usuarios pueden elegir qué utilidades instalar, en lugar de instalar todas por defecto. Esto da más control sobre lo que se añade al sistema.

- **Detección de PV Header antiguo y auto-fix**  
  Tras actualizar el sistema, el script post-update incluye ahora una comprobación de seguridad para discos físicos con headers LVM PV (Physical Volume) obsoletos.  
  Este issue puede ocurrir cuando las máquinas virtuales tienen acceso passthrough a discos y modifican involuntariamente la metadata del volumen. El script detecta y actualiza ahora automáticamente estos headers.  
  Si ocurre algún error durante el proceso, se muestra un warning al usuario.

- **Traducciones más rápidas en menús**  
  Varios menús de post-instalación con auto-traducciones se han optimizado para reducir tiempos de carga y mejorar la experiencia de usuario.


## 2025-04-14

### Añadido
- **Nuevo script: Disk Passthrough a un CT**
Introducido un nuevo script que permite asignar un disco físico dedicado a un contenedor (CT) en Proxmox VE.
Esta utilidad lista los discos físicos disponibles (excluyendo los discos de sistema y montados), permite al usuario seleccionar un contenedor y un disco, y luego formatea o reutiliza el disco antes de montarlo dentro del CT en un path especificado.
Soporta detección de filesystems existentes y asegura que los permisos estén correctamente configurados. Ideal para casos de uso como contenedores Samba, Nextcloud, o de videovigilancia.

### Mejorado  
- Identificación visual de discos para passthrough a VMs
Mejorada la lógica de detección de discos en el script Disk Passthrough a una VM incluyendo indicadores visuales y metadata.
Los discos muestran ahora tags como ⚠ In use, ⚠ RAID, ⚠ LVM, o ⚠ ZFS, facilitando reconocer su estado actual de un vistazo. Esto ayuda a prevenir errores de selección y mejora la claridad para el usuario.

## 2025-03-24  
### Mejorado  
- Mejorada la lógica para detectar discos físicos en el script **Disk Passthrough a una VM**. Anteriormente, el script mostraba en algunos setups discos que ya estaban montados en el sistema. Esta actualización asegura que solo se muestren discos no montados en Proxmox, previniendo confusión y conflictos potenciales.  

- Esta mejora asegura que los discos ya montados o asignados a otras VMs se excluyan de la lista de discos disponibles, proporcionando un proceso de selección más preciso y fiable.

## [1.1.1] - 2025-03-21
### Mejorado
- Mejorada la lógica del script post-install para prevenir sobrescribir o añadir ajustes duplicados si ajustes similares ya están configurados por el usuario.
- Añadida una nota de warning a la documentación explicando que usar diferentes scripts post-instalación no se recomienda para evitar conflictos y ajustes duplicados.

### Añadido
- **Crear VM Synology DSM**:  
  Un nuevo script que crea una VM para instalar Synology DSM. El script automatiza el proceso de descargar tres loaders distintos con la opción de usar un loader custom proporcionado por el usuario desde las opciones de almacenamiento local.  
  Además, permite el uso tanto de discos virtuales como físicos, que son asignados automáticamente por el script.  

  ![VM description](https://macrimi.github.io/ProxMenux/vm/synology/dsm_desc.png)
  
  *Figura 1: Resumen del setup de la VM Synology DSM.*

- **Nuevo menú VM Creation**:  
  Se ha creado un nuevo menú para habilitar la creación de VM desde plantillas o scripts custom.

- **Actualización del menú principal**:  
  Añadida una nueva entrada al menú principal para acceder al menú de creación de VM desde plantillas o scripts.

## 2025-03-06
### Añadido
- Completada la sección de documentación web para ampliar la información sobre scripts actualizados.

## [1.1.0] - 2025-03-04
### Añadido
- Creado un script post-install personalizable para Proxmox con 10 secciones y 35 opciones seleccionables distintas.

## [1.0.7] - 2025-02-17
### Añadido
- Creado un menú con scripts esenciales de la comunidad Proxmox VE Helper-Scripts.

## [1.0.6] - 2025-02-10
### Añadido
- Añadido soporte de traducción en tiempo real usando Google Translate.
- Modificados los scripts existentes para soportar múltiples idiomas.
- Actualizado el script de instalación para instalar y configurar:
  - `jq` (para gestionar datos JSON)
  - Python 3 y virtual environment (requerido para traducciones)
  - Google Translate (`googletrans`) (para soporte multi-idioma)
- Introducido soporte para los siguientes idiomas:
  - English
  - Spanish
  - French
  - German
  - Italian
  - Portuguese
- Creado un script de utilidad para funciones auxiliares que soportan la ejecución de menús y scripts.

## [1.0.5] - 2025-01-31
### Añadido
- Añadido el script **Repair Network**, que incluye:
  - Verify Network
  - Show IP Information
- Creado el **Network Menu** para gestionar funciones relacionadas con la red.

## [1.0.4] - 2025-01-20
### Añadido
- Creado un script para añadir un disco passthrough a una VM.
- Creado el **Storage Menu** para gestionar funciones relacionadas con almacenamiento.

## [1.0.3] - 2025-01-13
### Añadido
- Creado un script para importar imágenes de disco en una VM.

## [1.0.2] - 2025-01-09
### Modificado
- Actualizado el **script de configuración de Coral TPU** para:
  - Incluir también el setup de Intel iGPU.
  - Instalar drivers de GPU para aplicaciones de videovigilancia para soportar VAAPI y QuickSync.
- Añadida una función para **desinstalar ProxMenux**.

## [1.0.1] - 2025-01-03
### Añadido
- Creado un script para añadir **soporte Coral TPU en un LXC** para uso en programas de videovigilancia.

## [1.0.0] - 2024-12-18
### Añadido
- Release inicial de **ProxMenux**.
- Creado un script para añadir **drivers Coral TPU** a Proxmox.
