import requests


class ZabbixAPIError(Exception):
    pass


class ZabbixClient:
    def __init__(self, url_api, usuario=None, password=None, token_api=None, usar_token=False):
        self.url_api = url_api
        self.usuario = usuario
        self.password = password
        self.token_api = token_api
        self.usar_token = usar_token
        self.auth_token = token_api if usar_token else None

    def _request(self, method, params=None, auth=True, timeout=10):
        payload = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
            "id": 1,
        }

        headers = {
            "Content-Type": "application/json-rpc",
        }

        if auth and self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"

        try:
            response = requests.post(
                self.url_api,
                json=payload,
                timeout=timeout,
                headers=headers,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ZabbixAPIError(f"Error de conexión HTTP: {exc}")

        data = response.json()

        if "error" in data:
            mensaje = data["error"].get("message", "Error desconocido")
            detalle = data["error"].get("data", "")
            raise ZabbixAPIError(f"{mensaje}. {detalle}")

        return data.get("result")

    def login(self):
        if self.usar_token:
            if not self.token_api:
                raise ZabbixAPIError("No se ingresó token API.")
            return self.token_api

        if not self.usuario or not self.password:
            raise ZabbixAPIError("Debe ingresar usuario y contraseña.")

        result = self._request(
            "user.login",
            {
                "username": self.usuario,
                "password": self.password,
            },
            auth=False
        )

        self.auth_token = result
        return result

    def probar_conexion(self):
        self.login()

        version = self._request(
            "apiinfo.version",
            {},
            auth=False
        )

        return {
            "ok": True,
            "version": version,
            "mensaje": f"Conexión exitosa con Zabbix. Versión API: {version}"
        }

    def obtener_hosts(self):
        """
        Obtiene los hosts registrados en Zabbix junto con sus
        interfaces, grupos, templates y tags.
        """

        self.login()

        return self._request(
            "host.get",
            {
                "output": [
                    "hostid",
                    "host",
                    "name",
                    "status",
                ],
                "selectInterfaces": [
                    "interfaceid",
                    "type",
                    "main",
                    "useip",
                    "ip",
                    "dns",
                    "port",
                    "available",
                    "error",
                ],
                "selectHostGroups": [
                    "groupid",
                    "name",
                ],
                "selectParentTemplates": [
                    "templateid",
                    "host",
                    "name",
                ],
                "selectTags": "extend",
                "sortfield": "name",
                "sortorder": "ASC",
            },
            auth=True,
        )

    def obtener_interfaces_hosts(self, host_ids):
        """Lectura adicional para el monitor, sin cambiar la sincronización.

        Reutiliza la sesión de obtener_problemas_activos y solicita únicamente
        los hosts presentes en esa respuesta, en lotes de 200.
        """
        ids = sorted({str(h).strip() for h in host_ids if h is not None and str(h).strip()})
        if not ids:
            return []
        if not self.auth_token:
            self.login()
        hosts = []
        for inicio in range(0, len(ids), 200):
            hosts.extend(self._request("host.get", {
                "output": ["hostid"], "hostids": ids[inicio:inicio + 200],
                "selectInterfaces": ["interfaceid", "main", "useip", "ip", "dns", "type"],
            }, timeout=2) or [])
        return hosts

    def obtener_recuperaciones(self, event_ids):
        """Confirma recuperaciones por ID, sin inferirlas de problemas ausentes."""
        if not event_ids:
            return []
        self.login()
        recuperaciones = []
        for inicio in range(0, len(event_ids), 200):
            eventos = self._request("event.get", {
                "output": ["eventid", "r_eventid"],
                "eventids": event_ids[inicio:inicio + 200],
                "source": 0, "object": 0,
            })
            resueltos = [e for e in eventos if e.get("r_eventid") not in (None, "", "0", 0)]
            if not resueltos:
                continue
            recuperados = self._request("event.get", {
                "output": ["eventid", "clock"],
                "eventids": list({str(e["r_eventid"]) for e in resueltos}),
                "source": 0, "object": 0,
            })
            fechas = {str(e["eventid"]): e["clock"] for e in recuperados}
            for evento in resueltos:
                recovery_id = str(evento["r_eventid"])
                if recovery_id not in fechas:
                    raise ZabbixAPIError(f"No se pudo obtener la fecha del evento de recuperación {recovery_id}.")
                recuperaciones.append({
                    "eventid": str(evento["eventid"]),
                    "r_eventid": recovery_id, "r_clock": fechas[recovery_id],
                })
        return recuperaciones

    def obtener_problemas_activos(self):
        """
        Consulta problemas activos desde Zabbix.
        Primero obtiene los problemas con problem.get.
        Luego obtiene los hosts asociados usando trigger.get.
        """

        self.login()

        problemas = self._request(
            "problem.get",
            {
                "output": [
                    "eventid",
                    "objectid",
                    "name",
                    "severity",
                    "clock",
                    "acknowledged"
                ],
                "selectTags": "extend",
                "recent": False,
                "sortfield": "eventid",
                "sortorder": "DESC"
            },
            auth=True
        )

        if not problemas:
            return []

        trigger_ids = []

        for problema in problemas:
            objectid = problema.get("objectid")

            if objectid:
                trigger_ids.append(objectid)

        triggers = self._request(
            "trigger.get",
            {
                "output": [
                    "triggerid",
                    "description"
                ],
                "triggerids": trigger_ids,
                "selectHosts": [
                    "hostid",
                    "host",
                    "name"
                ]
            },
            auth=True
        )

        mapa_triggers = {}

        for trigger in triggers:
            mapa_triggers[trigger.get("triggerid")] = trigger

        for problema in problemas:
            trigger_id = problema.get("objectid")
            trigger = mapa_triggers.get(trigger_id)

            if trigger:
                problema["hosts"] = trigger.get("hosts", [])
            else:
                problema["hosts"] = []

        return problemas
