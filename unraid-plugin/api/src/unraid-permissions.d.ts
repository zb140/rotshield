declare module "@unraid/shared/use-permissions.directive.js" {
    export enum AuthAction {
        READ_ANY = "READ_ANY",
    }

    export enum Resource {
        SERVICES = "SERVICES",
    }

    export function UsePermissions(permissions: {
        action: AuthAction;
        resource: Resource;
    }): MethodDecorator;
}
