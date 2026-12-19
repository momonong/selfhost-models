from selfhost_models.cball import LabGateway, serve
import registry


class ManagedGateway(LabGateway):
    def allowed_models(self, headers):
        channel=headers.get_all('X-Cball-Channel',[])
        if channel==['public']:
            return registry.authorize(headers)
        caller=self.identify(headers.get_all('Authorization',[]))
        if (channel==['private'] and caller=='neuroai') or (channel==['studio'] and caller=='studio'):
            return self.grants[caller]
        return None


if __name__=='__main__':
    serve('/run/cball/gateway.json',server_class=ManagedGateway)
